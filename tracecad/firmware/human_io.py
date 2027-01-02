"""Conservative tracing of visible and touchable parts to MCU pins."""

import re

from tracecad.firmware.inventory import target_emulator
from tracecad.firmware.pins import format_pin
from tracecad.sim import models

_NO_PIN = "Its pin is not connected to a microcontroller pin."
_DRIVEN = "It is driven through another part, so its state is not known."
_NO_RAIL = "Its other side is not on ground or a supply."
_NO_MODEL = "This relay has no model with a known pinout."


def _rail(net):
    """Recognize common rail names only; unknown names are not assumed to be rails."""
    net = net.upper()
    if net.startswith("-"):
        return None
    if net in {"GND", "AGND", "DGND", "PGND", "VSS"}:
        return 0
    if net in {"3V3", "+3V3", "+3.3V", "3.3V", "V3V3", "5V", "+5V", "VCC", "VDD",
               "VBUS", "VIN", "VBAT", "VSYS", "VSYS_SW"} or re.search(r"(?:^|[_+])(?:3V3|5V)$", net):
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


def _other(part, net):
    pins = list(part.get("pins", {}).values())
    return next((pin for pin in pins if pin and pin != net), None) if net in pins else None


def _rails(components):
    rails = {net for part in components for net in part.get("pins", {}).values() if net and _rail(net) == 1}
    for part in components:
        pins = part.get("pins", {})
        if any(str(part.get(key) or "").upper().startswith(("AP2112", "TLV704"))
               for key in ("value", "mpn")) and pins.get("1"):
            rails.add(pins["1"])
    changed = True
    while changed:
        changed = False
        for part in components:
            text = " ".join(str(part.get(key) or "") for key in ("value", "mpn")).upper()
            is_pfet = any(token in text for token in ("P-FET", "PFET", "PMOS", "P-MOS", "P-CHANNEL"))
            if not (part.get("ref", "").startswith("Q") and is_pfet or "LOAD SWITCH" in text):
                continue
            pins = part.get("pins", {})
            nets = (set(pins.values()) - {pins.get("1"), ""} if part.get("ref", "").startswith("Q")
                    else {pins.get("VIN"), pins.get("VOUT")} - {None, ""})
            if nets & rails:
                new = nets - rails
                new = {net for net in new if _rail(net) != 0}
                if new:
                    rails.update(new)
                    changed = True
    return rails


def _level(net, rails):
    return 1 if net in rails else _rail(net or "")


def _rail_path(net, resistors, rails):
    level = _level(net, rails)
    if level is not None:
        return level, None
    paths = [(_level(_other(r, net), rails), r["ref"]) for r in resistors if _other(r, net)]
    paths = [path for path in paths if path[0] is not None]
    return paths[0] if len(paths) == 1 else (None, None)


def _led_color(component):
    text = " ".join(str(component.get(k) or "") for k in ("mpn", "value"))
    text += " " + " ".join(component.get("pins", {}).values())
    text = text.upper()
    patterns = {
        "red": r"SURCK|(?<![A-Z])RED(?![A-Z])|_R(?:K)?(?:$|[^A-Z])",
        "green": r"ZGCK|(?<![A-Z])(?:GREEN|GRN)(?![A-Z])|_G(?:K)?(?:$|[^A-Z])",
        "blue": r"QBC|(?<![A-Z])(?:BLUE|BLU)(?![A-Z])|_B(?:K)?(?:$|[^A-Z])",
        "amber": r"(?<![A-Z])(?:AMBER|AMB|YELLOW|YEL)(?![A-Z])|_Y(?:$|[^A-Z])",
    }
    matches = [color for color, pattern in patterns.items() if re.search(pattern, text)]
    return matches[0] if len(matches) == 1 else None


def _resistance(value):
    tokens = str(value or "").strip().split()
    if not tokens:
        return None
    value = tokens[0].upper().replace("Ω", "")
    match = re.fullmatch(r"(\d+)([RKM])(\d+)", value)
    if match:
        number, suffix, fraction = match.groups()
        return float(f"{number}.{fraction}") * {"R": 1, "K": 1000, "M": 1000000}[suffix]
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([RKM]?)", value)
    return float(match[1]) * {"": 1, "R": 1, "K": 1000, "M": 1000000}[match[2]] if match else None


def _analog_rows(components, mcus, resistors, rails, rows):
    used_pins = {(row["mcu"], row["gpio"]) for row in rows if row["traced"]}
    used_refs = {row["ref"] for row in rows}
    result = []
    for mcu in mcus:
        if target_emulator(mcu.get("target")) != "qemu-esp32":
            continue
        for gpio_text, net in sorted(mcu["pins"].items(), key=lambda item: int(item[0])):
            gpio = int(gpio_text)
            if not 32 <= gpio <= 39 or not net or (mcu["ref"], gpio) in used_pins:
                continue
            nodes = [(net, None)] + [(_other(r, net), r["ref"]) for r in resistors if _other(r, net)]
            gate_nets = {net} | {node for node, _ in nodes[1:] if _level(node, rails) is None}
            if any(p.get("ref", "").startswith("Q") and p.get("pins", {}).get("1") in
                   gate_nets
                   for p in components):
                continue
            found = None
            for node, via in nodes:
                connected = [p for p in components if node in p.get("pins", {}).values()]
                for part in connected:
                    pins = list(part.get("pins", {}).values())
                    library = part.get("footprint", "").split(":")[0]
                    if (library.startswith("Potentiometer_") or part["ref"].startswith(("RV", "VR"))) and len(pins) == 3:
                        levels = {_level(n, rails) for n in pins if n != node}
                        if levels >= {0, 1}:
                            found = (part, "pot", via, 1650,
                                     {"unit": "%", "factor": round(100 / 3300, 8), "source_net": None})
                            break
                if found:
                    break
                branches = [(p, _other(p, node)) for p in connected if len(p.get("pins", {})) == 2]
                for part, other in branches:
                    text = " ".join(str(part.get(k) or "") for k in ("footprint", "value", "mpn", "ref")).upper()
                    sensor = ("thermistor" if any(x in text for x in ("THERMISTOR", "NTC", "PTC"))
                              or part["ref"].startswith(("RT", "TH")) else
                              "ldr" if "LDR" in text or "PHOTO" in text else None)
                    if sensor and any(p in resistors and _level(n, rails) == 1 - _level(other, rails)
                                      for p, n in branches if _level(other, rails) in (0, 1)):
                        found = (part, sensor, via, 1650, None)
                        break
                if found:
                    break
                bottoms = [(p, n) for p, n in branches if p in resistors and _level(n, rails) == 0]
                tops = [(p, n) for p, n in branches if p in resistors and n and (
                    _level(n, rails) == 1 or n.upper().startswith(("VBAT", "VIN", "LINK", "VBUS", "VSYS")))]
                if len(bottoms) == len(tops) == 1:
                    top, source = tops[0]
                    rt, rb = _resistance(top.get("value")), _resistance(bottoms[0][0].get("value"))
                    if rt is not None and rb:
                        upper = source.upper()
                        ratio = (rt + rb) / rb
                        if "BAT" in upper:
                            default = min(3300, max(0, round(3900 / ratio)))
                        elif any(token in upper for token in ("LINK", "USB", "VBUS", "EXT")):
                            default = 0
                        elif re.search(r"(?:^|[_+])5V$", upper):
                            default = min(3300, max(0, round(5000 / ratio)))
                        elif _level(source, rails) == 1:
                            default = min(3300, max(0, round(3300 / ratio)))
                        else:
                            default = 1650
                        found = (top, "divider", via, default,
                                 {"unit": "V", "factor": round(ratio / 1000, 9), "source_net": source})
                        break
            if found:
                part, kind, via, default, scale = found
                ref = part["ref"]
                label = (part.get("value") or ref) if kind == "pot" else (
                    part.get("value") or net if kind in {"thermistor", "ldr"} else net)
            elif (not net.upper().endswith(("_N", "_B", "_IRQ", "_INT", "_FLT", "_PG")) and
                  (net.upper().endswith(("_SNS", "_ADC", "_SENSE", "_AIN")) or
                   net.upper().startswith(("ADC", "AIN", "CC1", "CC2", "SNS_")))):
                ics = [p for p in components if p.get("ref", "").startswith("U")
                       and p["ref"] != mcu["ref"] and net in p.get("pins", {}).values()]
                kind = "cc" if net.upper().startswith(("CC1", "CC2")) else "sensor" if ics else "pin"
                ref = ics[0]["ref"] if len(ics) == 1 else f"{mcu['ref']}:{format_pin(mcu.get('target'), gpio)}"
                label, via, default, scale = net, None, 0 if kind == "cc" else 1650, None
            else:
                continue
            if ref in used_refs:
                ref = f"{mcu['ref']}:{format_pin(mcu.get('target'), gpio)}"
                while ref in used_refs:
                    ref += "_"
            used_refs.add(ref)
            result.append({"ref": ref, "kind": "analog", "analog_kind": kind, "label": label,
                           "mcu": mcu["ref"], "gpio": gpio, "net": net, "active": None,
                           "released": None, "pull": None, "via": via, "strap": False,
                           "traced": True, "reason": None, "default_mv": default, "scale": scale})
    return result


def parts(design: dict, mcus: list[dict]) -> list[dict]:
    components = design.get("components", [])
    valid = [mcu for mcu in mcus if not mcu.get("issues")]
    resistors = _resistors(components)
    rails = _rails(components)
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
        if kind == "led":
            text = " ".join(str(component.get(k) or "") for k in ("value", "mpn", "footprint")).upper()
            if any(token in text for token in ("WS2812", "SK6812", "APA102", "NEOPIXEL")) or len(
                    {net for net in component.get("pins", {}).values() if net}) > 2:
                continue
        row = {"ref": component["ref"], "kind": kind, "label": component.get("value", ""),
               "mcu": None, "gpio": None, "net": None, "active": None, "released": None,
               "pull": None, "via": None, "strap": False, "traced": False, "reason": _NO_PIN}
        pins = component.get("pins", {})
        if kind == "led" and (color := _led_color(component)):
            row["color"] = color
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
        candidates = [(candidate, other, active) for net, other, active in sides if _level(net, rails) is None
                      for candidate in _candidates(net, valid, resistors)]
        if kind == "button" and not candidates:
            for net, other, active in sides:
                rail = _level(other, rails)
                if rail not in (0, 1):
                    continue
                for diode in components:
                    dpins = diode.get("pins", {})
                    if not diode.get("footprint", "").split(":")[0].startswith("Diode_") or len(dpins) != 2:
                        continue
                    button_pin, gpio_pin = ("1", "2") if rail == 0 else ("2", "1")
                    if dpins.get(button_pin) == net:
                        candidates.extend(((m, g, n, diode["ref"]), other, active)
                                          for m, g, n, _ in _candidates(dpins.get(gpio_pin), valid, resistors))
        if len(candidates) == 1:
            (mcu, gpio, pin_net, via), other, active = candidates[0]
            rail, rail_via = _rail_path(other, resistors, rails) if kind != "button" else (_level(other, rails), None)
            if rail is None or (kind != "button" and rail != 1 - active):
                row["reason"] = _NO_RAIL
            else:
                active = rail if kind == "button" else active
                released = 1 - active if kind == "button" else None
                pull = (any(pin_net in r["pins"].values()
                            and any(_level(n, rails) == released for n in r["pins"].values())
                            for r in resistors) if kind == "button" else None)
                row.update(mcu=mcu["ref"], gpio=gpio, net=pin_net, active=active, released=released,
                           pull=pull, via=via or rail_via, strap=gpio == 0 and target_emulator(mcu["target"]) == "qemu-esp32",
                           traced=True, reason=None)
        elif not candidates:
            row["reason"] = _DRIVEN if any(
                net and any(net in p.get("pins", {}).values() and p.get("ref", "").startswith("Q")
                            for p in components) for net, _, _ in sides) else _NO_PIN
        rows.append(row)
    rows.extend(_analog_rows(components, valid, resistors, rails, rows))
    return sorted(rows, key=lambda row: _natural(row["ref"]))
