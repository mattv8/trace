"""Fixed component emitters and manufacturer package pinouts."""

from copy import deepcopy

from . import buck, buck_average, photomos, supervisor, switching, tps3808
from .buck_lmr36510 import SwitchingLMR36510A
from .fuse import FUSE0466, ThermalFuse
from .power_path import AP2112, TPS2116, PowerMux
from .protection import SMAJ33A, SS110, TVS

_LMR36510A = ("LMR36510ADDAR", "123456789", "Texas Instruments",
              "Package_SO:Texas_HTSOP-8-1EP_3.9x4.9mm_P1.27mm_EP2.95x4.9mm_Mask2.4x3.1mm_ThermalVias")
# Pads follow the emitter's terminal order, not numeric package order. An empty MPN is a generic device.
_PACKAGES = {
    "aqy212sx": (photomos, "AQY212SX", "1234", "Panasonic", "Package_SO:SO-4_4.4x4.3mm_P2.54mm"),
    "ss110": (SS110, "SS110", "21", "Taiwan Semiconductor", "Diode_SMD:D_SMA"),
    "smaj33a": (SMAJ33A, "SMAJ33A", "21", "Bourns", "Diode_SMD:D_SMA"),
    "fuse0466": (FUSE0466, "0466.750NR", "12", "Littelfuse", "Fuse:Fuse_1206_3216Metric"),
    "lmr36510a": (buck, *_LMR36510A),
    "lmr36510a_switching": (SwitchingLMR36510A, *_LMR36510A),
    "buck_averaged": (buck_average, "", "", "", ""),
    "buck_switching": (switching, "", "", "", ""),
    "power_mux": (PowerMux, "", "", "", ""),
    "thermal_fuse": (ThermalFuse, "", "", "", ""),
    "tvs": (TVS, "", "", "", ""),
    "tps2116": (TPS2116, "TPS2116DRLR", "1234567", "Texas Instruments", "Package_TO_SOT_SMD:SOT-583-8"),
    "ap2112": (AP2112, "AP2112K-3.3TRG1", "1235", "Diodes Incorporated", "Package_TO_SOT_SMD:SOT-23-5"),
    "tlv803ea29": (supervisor, "TLV803EA29DBZR", "123", "Texas Instruments", "Package_TO_SOT_SMD:SOT-23"),
    "tps3808g01": (tps3808, "TPS3808G01DBVR", "12356", "Texas Instruments", "Package_TO_SOT_SMD:SOT-23-6"),
}
DEVICES = {name: package[0] for name, package in _PACKAGES.items()}
# What a version entry says about the release itself. It stays out of the manifest, so no digest and no deck changes.
_RELEASE_NOTES = ("digest", "known_fault")


def versions(name: str) -> dict[str, dict]:
    """Released versions, oldest first, as changes from the current manifest."""
    return getattr(DEVICES[name], "VERSIONS", {"1": {}})


def known_fault(name: str, version: str) -> str | None:
    """A proven fault of a released version that no run reports by itself, and the version that cures it."""
    released = versions(name)
    fault = released[version].get("known_fault")
    if fault is None:
        return None
    later = list(released)[list(released).index(version) + 1:]
    cure = next((candidate for candidate in later if "known_fault" not in released[candidate]), None)
    return f"{fault} {f'Version {cure} cures it.' if cure else 'No released version cures it yet.'}"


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
