"""Quasistatic current sharing. All power paths transfer current between real pins."""

from typing import ClassVar

from .power_path import _gate, _validate


def _setting_voltage(ilim, gnd, powered):
    # Undo the bias taper before inferring resistance. Near lockout the lower pin
    # voltage must not raise the programmed limit. Bound division when the bias is off.
    return f"max(0.001,v({ilim},{gnd})/max(1e-9,{powered}))"


class TPS22950:
    TERMINALS = ("on", "vin", "gnd", "ilim", "vout", "flt")
    CURRENTS = ("input",)
    FAULTS = ()
    VERSIONS: ClassVar[dict] = {"1": {"named_in_results": True}}
    DEFAULTS: ClassVar[dict] = {"current_scale": 1.0}
    LIMITATIONS = (
        ("TPS22950C steady-state approximation. Connect ILIM to ground through 19.2 kΩ for 50 mA; "
        "current_scale 0.68 and 1.32 give the low and high corners at that setting."),
        ("Ideal reverse blocking, assumed 0.1 Ω path and 10 µA ILIM sensing current with VIN powered. No timing, thermal "
        "shutdown, retry, discharge or FLT response. Not a model of the latch-off variant."),
    )

    @staticmethod
    def validate(parameters):
        _validate(parameters, {"current_scale": (0.68, 1.32)})

    @staticmethod
    def emit(part, index, fault):
        on, vin, gnd, ilim, out, flt = part.nodes
        scale = part.parameters["current_scale"]
        powered = _gate(f"v({vin},{gnd})", 1.8)
        # At full bias 10 µA through 19.2 kΩ gives 0.192 V.
        limit = f"min(2,0.05*{scale:.17g}*(0.192/{_setting_voltage(ilim, gnd, powered)})^1.072)"
        enabled = _gate(f"v({on},{gnd})", 1) + "*" + powered
        return [
            f"bsetlimit{index} {gnd} {ilim} i=10u*{powered}",
            f"rsetlimit{index} {ilim} {gnd} 1g",
            f"rflag{index} {flt} {gnd} 1g",
            f"vinputz{index} {vin} swinz{index} 0",
            f"bswitch{index} swinz{index} {out} i={enabled}*min({limit},max(0,v({vin},{out})/0.1))",
        ]


class BQ24074:
    TERMINALS = ("ts", "bat", "bat2", "ce", "en2", "en1", "pgood", "vss", "chg", "out", "out2",
                 "ilim", "in", "tmr", "iterm", "iset", "ep")
    CURRENTS = ("input", "battery")
    FAULTS = ()
    DEFAULTS: ClassVar[dict] = {}
    LIMITATIONS = (
        ("Quasistatic BQ24074 power path. Use EN2/EN1 low for USB100 or high/low for external ILIM. "
        "Positive battery current charges the cell. Use a separate cell model or stated terminal voltage."),
        ("PGOOD and CHG are open drain, without deglitch. No timers, termination, temperature, faults or "
        "battery chemistry. TS is assumed valid. TMR, ITERM and TS have only numerical bleeds."),
        ("Typical limits. Smoothed transitions, 0.2 Ω pass and supplement paths, 100 µA ILIM sensing with IN powered and "
        "a 0.1 V load-priority band are approximations. Check the example land pattern against the package."),
        ("For current-limited startup, use a transient with external IN, OUT and BAT bypass capacitors and "
         "declared initial voltages. External ILIM has no USB input-voltage regulation. A weak source can "
         "collapse or cycle in hardware; the smoothed input lockout may settle instead."),
        ("With no usable input, BAT supplies OUT through a 50 mΩ approximation with no fixed drop. "
         "With valid input, supplement enters at about 40 mV of BAT-to-OUT drop. No supplement hysteresis "
         "or battery-path short-circuit protection is modeled."),
    )
    VERSIONS: ClassVar[dict] = {
        "1": {"named_in_results": True, "digest": "6ce3d6ec7bd17f8d13154b84750997836b6998da3f5d45470b9524a80d24484a"},
        "2": {"named_in_results": True, "digest": "57f923a77ec7207108127b36783d028ab34f91849e7888fc6b447925e45df143",
              "optional_open": ["iterm"], "limitations": [
            *LIMITATIONS,
            ("Precharge and fast-charge requests blend linearly from 1.79 to 1.81 V BAT for numerical convergence. "
             "This transition is an approximation, not a validated device characteristic."),
        ]},
    }

    @staticmethod
    def validate(parameters):
        _validate(parameters, {})

    @staticmethod
    def emit(part, index, fault):
        ts, bat, bat2, ce, en2, en1, pg, gnd, chg, out, out2, ilim, vin, tmr, term, iset, ep = part.nodes
        usb = f"(1-{_gate(f'v({en2},{gnd})', 1)})"
        high = _gate(f"v({en1},{gnd})", 1)
        powered = _gate(f"v({vin},{gnd})", 3.3)
        valid = f"({powered}*{_gate(f'v({vin},{bat})', 0.08)})"
        usb_limit = f"((0.095+0.38*{high})*min(1,max(0,(v({vin},{gnd})-4.45)/0.1)))"
        external = f"((1-{high})*min(1.5,0.155/{_setting_voltage(ilim, gnd, powered)}))"
        limit = f"({usb}*{usb_limit}+(1-{usb})*{external})"
        demand = f"max(0,min(v({vin},{out})/0.2,(4.4-v({out},{gnd}))/0.02))"
        # ISET mirrors 1/400 of charge current. Its two setpoints correspond to 88 and 890 AΩ.
        target = f"(0.22+2.005*{_gate(f'v({bat},{gnd})', 3)})"
        fast = f"min(1.5,max(0,10*({target}-v({iset},{gnd}))))"
        request = f"(v({bat},{gnd})<1.8 ? 0.0075 : {fast})"
        if part.manifest.get("version") != "1":
            blend = f"min(1,max(0,(v({bat},{gnd})-1.79)/0.02))"
            request = f"((1-{blend})*0.0075+{blend}*{fast})"
        priority = f"min(1,max(0,(v({out},{gnd})-4.2)/0.1))"
        enabled = f"(1-{_gate(f'v({ce},{gnd})', 1)})"
        charge = f"{enabled}*{valid}*{priority}*min({request},max(0,(4.2-v({bat},{gnd}))/0.1))"
        # SLUS810N §8.5 separates zero-input BAT-to-OUT dropout from the supplement entry threshold.
        supplement_margin = f"0.04*{valid}"
        battery_path_ohm = f"(0.05+0.15*{valid})"
        discharge = f"max(0,(v({bat},{out})-{supplement_margin})/{battery_path_ohm})"
        return [
            *(f"rbqpad{n}z{index} {a} {b} 1u" for n, (a, b) in enumerate(
                [(bat, bat2), (out, out2), (ep, gnd)]) if a != b),
            *(f"rbq{n}z{index} {pin} {gnd} 1g" for n, pin in enumerate(
                [ts, tmr, term, ilim, iset, out, bat, chg, pg, vin]) if pin != gnd),
            f"bbqlimit{index} {gnd} {ilim} i=100u*{powered}",
            f"vinputz{index} {vin} bqinz{index} 0",
            f"bbqpass{index} bqinz{index} {out} i={valid}*min({limit},{demand})",
            f"vbatteryz{index} bqbatz{index} {bat} 0",
            f"bbqcharge{index} {out} bqbatz{index} i={charge}-{discharge}",
            f"bbqiset{index} {gnd} {iset} i=max(0,i(vbatteryz{index}))/400",
            f"bbqpg{index} {pg} {gnd} i=v({pg},{gnd})*{valid}/10",
            f"bbqchg{index} {chg} {gnd} i=v({chg},{gnd})*(i(vbatteryz{index})>1u ? 0.1 : 0)",
        ]
