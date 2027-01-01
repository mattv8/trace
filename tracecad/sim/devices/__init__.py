"""Fixed component emitters and manufacturer package pinouts."""

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass, field
from itertools import permutations

from . import (
    buck,
    buck_average,
    photomos,
    supervisor,
    switching,
    tlv803ea29dckr,
    tps3808,
    tps3890,
    tps63802,
)
from .buck_lmr36510 import SwitchingLMR36510A
from .charging import BQ24074, TPS22950
from .efuse import EfuseFlt, EfuseQod
from .fuse import FUSE0466, ThermalFuse
from .power_path import AP2112, TPS2116, PowerMux
from .protected_path import ProtectedPowerPath
from .protection import SMAJ33A, SMF6_0A_TSC, SS110, TVS

_LMR36510A = ("LMR36510ADDAR", "123456789", "Texas Instruments",
              "Package_SO:Texas_HTSOP-8-1EP_3.9x4.9mm_P1.27mm_EP2.95x4.9mm_Mask2.4x3.1mm_ThermalVias")
# Pads follow the emitter's terminal order, not numeric package order. An empty MPN is a generic device.
_PACKAGES = {
    "tps63802": (tps63802, "TPS63802DLAR", tuple(map(str, range(1, 11))), "Texas Instruments", "Project:ti-dla0010a"),
    "tps22950": (TPS22950, "TPS22950CDDCR", "123456", "Texas Instruments", "Package_TO_SOT_SMD:SOT-23-6"),
    "bq24074": (BQ24074, "BQ24074RGTR", tuple(map(str, range(1, 18))), "Texas Instruments",
                "Package_DFN_QFN:VQFN-16-1EP_3x3mm_P0.5mm_EP1.68x1.68mm"),
    "aqy212sx": (photomos, "AQY212SX", "1234", "Panasonic", "Package_SO:SO-4_4.4x4.3mm_P2.54mm"),
    "ss110": (SS110, "SS110", "21", "Taiwan Semiconductor", "Diode_SMD:D_SMA"),
    "smaj33a": (SMAJ33A, "SMAJ33A", "21", "Bourns", "Diode_SMD:D_SMA"),
    "smf6_0a_tsc": (SMF6_0A_TSC, "SMF6.0A", "21", "Taiwan Semiconductor", "Diode_SMD:D_SOD-123F"),
    "fuse0466": (FUSE0466, "0466.750NR", "12", "Littelfuse", "Fuse:Fuse_1206_3216Metric"),
    "lmr36510a": (buck, *_LMR36510A),
    "lmr36510a_switching": (SwitchingLMR36510A, *_LMR36510A),
    "buck_averaged": (buck_average, "", "", "", ""),
    "buck_switching": (switching, "", "", "", ""),
    "power_mux": (PowerMux, "", "", "", ""),
    "protected_path": (ProtectedPowerPath, "", "", "", ""),
    "efuse_qod": (EfuseQod, "", "", "", ""),
    "efuse_flt": (EfuseFlt, "", "", "", ""),
    "thermal_fuse": (ThermalFuse, "", "", "", ""),
    "tvs": (TVS, "", "", "", ""),
    "tps2116": (TPS2116, "TPS2116DRLR", "1234567", "Texas Instruments", "Package_TO_SOT_SMD:SOT-583-8"),
    "ap2112": (AP2112, "AP2112K-3.3TRG1", "1235", "Diodes Incorporated", "Package_TO_SOT_SMD:SOT-23-5"),
    "tlv803ea29": (supervisor, "TLV803EA29DBZR", "123", "Texas Instruments", "Package_TO_SOT_SMD:SOT-23"),
    "tlv803ea29dckr": (tlv803ea29dckr, "TLV803EA29DCKR", "123", "Texas Instruments", "Package_TO_SOT_SMD:SOT-323_SC-70"),
    "tps3808g01": (tps3808, "TPS3808G01DBVR", "12356", "Texas Instruments", "Package_TO_SOT_SMD:SOT-23-6"),
    "tps389001dser": (tps3890, "TPS389001DSER", "123456", "Texas Instruments", "Package_SON:WSON-6_1.5x1.5mm_P0.5mm"),
}
DEVICES = {name: package[0] for name, package in _PACKAGES.items()}


@dataclass(frozen=True)
class StartFacts:
    """What a start from declared voltages has to know about a part, and its connections do not show.

    `feeds`: terminals that together define the voltage of another one once a supply reaches one of them. A chip feeds
    none of its own supply pins, although its model may draw or return a current there. `rests`: terminals that the part
    holds near its ground until it runs, so that is where they start. `sides`: terminals that share a current, where
    something else couples them with the others. `opened` and `shorted`: the faults that open or short a side, by its
    place. `settled_delays`: its delays start as if the voltages at time zero had stood for long.
    """

    feeds: tuple[tuple[tuple[str, ...], str], ...] = ()
    rests: tuple[str, ...] = ()
    sides: tuple[tuple[str, ...], ...] = ()
    opened: dict[str, int] = field(default_factory=dict)
    shorted: dict[str, int] = field(default_factory=dict)
    settled_delays: bool = False


def _among(*terminals: str) -> tuple[tuple[tuple[str, ...], str], ...]:
    """Each of these terminals can pass a supply on to every other one."""
    return tuple(((first,), second) for first, second in permutations(terminals, 2))


_CONVERTER_START = StartFacts(rests=("sw",))
_SUPERVISOR_START = StartFacts(feeds=((("gnd",), "reset"),), settled_delays=True)
_AMPLIFIER_START = StartFacts(feeds=((("vp", "vn"), "out"),))
_START_FACTS = {
    "tps63802": StartFacts(),
    "tps22950": StartFacts(feeds=((("vin",), "vout"), (("vin", "gnd"), "ilim"))),
    "bq24074": StartFacts(feeds=((("in",), "out"), (("bat",), "out"),
                                 *((("in", "vss"), pin) for pin in ("bat", "ilim", "iset", "pgood", "chg")),
                                 *_among("out", "out2"), *_among("bat", "bat2"))),
    "aqy212sx": StartFacts(feeds=(*_among("anode", "cathode"), *_among("a", "b")), sides=(("anode", "cathode"), ("a", "b")),
                           opened={"led_open": 0, "contact_open": 1}, shorted={"contact_short": 1}, settled_delays=True),
    "lmr36510a": _CONVERTER_START, "lmr36510a_switching": _CONVERTER_START,
    "buck_averaged": _CONVERTER_START, "buck_switching": _CONVERTER_START,
    "power_mux": StartFacts(feeds=((("in1",), "out"), (("in2",), "out"))),
    "protected_path": StartFacts(feeds=((("in",), "out"),)),
    "efuse_qod": StartFacts(feeds=((("in",), "out"), (("gnd",), "qod"))),
    "efuse_flt": StartFacts(feeds=((("in",), "out"),)),
    "tps2116": StartFacts(feeds=((("in1",), "out1"), (("in2",), "out1"), *_among("out1", "out2"))),
    "ap2112": StartFacts(feeds=((("vin", "gnd"), "out"),)),
    "tlv803ea29": _SUPERVISOR_START, "tlv803ea29dckr": _SUPERVISOR_START, "tps3808g01": _SUPERVISOR_START,
    "tps389001dser": StartFacts(feeds=((("gnd",), "reset"), (("vdd", "gnd"), "ct")), settled_delays=True),
    # Elements of the simulator, which are no packaged parts.
    "regulator": StartFacts(feeds=((("in", "gnd"), "out"),)),
    "opamp": _AMPLIFIER_START, "comparator": _AMPLIFIER_START,
    "switch": StartFacts(feeds=_among("p", "n")),
    "nmos": StartFacts(feeds=_among("d", "s")), "pmos": StartFacts(feeds=_among("d", "s")),
    "npn": StartFacts(feeds=_among("c", "b", "e")), "pnp": StartFacts(feeds=_among("c", "b", "e")),
}


def start_facts(kind: str) -> StartFacts:
    return _START_FACTS.get(kind, StartFacts())


# What a version entry says about the release itself. It stays out of the manifest, so no digest and no deck changes.
# `named_in_results` marks a release from after 24 December 2026. Results have named their models since then.
_RELEASE_NOTES = ("digest", "known_fault", "cured_by", "limitation_correction", "named_in_results")


def versions(name: str) -> dict[str, dict]:
    """Released versions, oldest first, as changes from the current manifest."""
    return getattr(DEVICES[name], "VERSIONS", {"1": {}})


def known_fault(name: str, version: str) -> str | None:
    """A proven fault of a released version that no run reports by itself, and the version that cures it.

    The author of the note states the cure in `cured_by`. A later version without a note is no proof of one.
    """
    entry = versions(name)[version]
    if "known_fault" not in entry:
        return None
    cure = entry.get("cured_by")
    return f"{entry['known_fault']} {f'Version {cure} cures it.' if cure else 'No released version cures it yet.'}"


def current_limitations(model: dict) -> list[str]:
    """Apply later advice to live displays only, never to the manifest hashed with the circuit."""
    if model["kind"] not in DEVICES:
        return model["limitations"]
    correction = versions(model["kind"])[model["version"]].get("limitation_correction")
    if not correction:
        return model["limitations"]
    return [correction["replacements"].get(note, note) for note in model["limitations"]]


def limitations_digest(manifest: dict) -> str:
    return hashlib.sha256(json.dumps(current_limitations(manifest)).encode()).hexdigest()


def release_notices_for(kind: str, version: str) -> list[dict]:
    entry = versions(kind)[version]
    notices = []
    if fault := known_fault(kind, version):
        notice = {"code": "KNOWN_FAULT", "version": version, "message": fault}
        if "cured_by" in entry:
            notice["cured_by"] = entry["cured_by"]
        notices.append(notice)
    if correction := entry.get("limitation_correction"):
        notices.append({"code": "LIMITATION_CORRECTION", "version": version, "message": correction["message"]})
    return notices


def describe(name: str, version: str | None = None) -> dict:
    from ..characterization import lookup

    device, mpn, pads, manufacturer, footprint = _PACKAGES[name]
    released = versions(name)
    version = version or list(released)[-1]
    changes = deepcopy({key: value for key, value in released[version].items() if key not in _RELEASE_NOTES})
    return {
        "id": name, "kind": name, "mpn": mpn, "version": version,
        "manufacturer": manufacturer, "footprint": footprint,
        "pin_map": dict(zip(device.TERMINALS, pads, strict=True)) if pads else {},
        "terminals": list(device.TERMINALS), "parameters": dict(device.DEFAULTS),
        "currents": list(device.CURRENTS), "faults": list(device.FAULTS),
        "source": "Built-in behavioral approximation", "license": "project",
        "characterization": lookup(name) if "characterization" not in changes else {},
        "limitations": list(device.LIMITATIONS),
        "effects": ["op", "tran"], "verified": False, "private": False, "qualification_eligible": False,
        **changes,
    }
