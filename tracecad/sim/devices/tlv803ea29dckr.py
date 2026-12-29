"""TLV803EA29DCKR SC-70 open-drain reset supervisor."""

from copy import deepcopy
from dataclasses import replace

from ..connectivity import Element
from . import supervisor

CATEGORY = supervisor.CATEGORY
TERMINALS = supervisor.TERMINALS
CURRENTS = supervisor.CURRENTS
FAULTS = supervisor.FAULTS
DEFAULTS = dict(supervisor.DEFAULTS)
LIMITATIONS = [
    ("Exploratory behavioural approximation, not measured or qualified. TI TLV803E SLVSES2J "
     "(https://www.ti.com/lit/ds/symlink/tlv803e.pdf), table 6-1 and ordering information: "
     "DCK SC-70 package, A29 threshold 2.93 V, nominal 200 ms delay and active-low open-drain RESET; "
     "electrical limits are in sections 7.5–7.6."),
    ("With sufficiently resolved inputs, RESET follows the model rules for accepted solver steps. "
     "Real parts vary; see characterization. Coarse steps can cause early, late or missing assertions. "
     "Refine max_step_s and compare timing, including for a single curved dip."),
    *supervisor.LIMITATIONS[1:3],
    *supervisor.LIMITATIONS[4:],
]
VERSIONS = {
    "1": {
        "digest": "ed1a411cb8c8e240b816917636613cdf29d8aa0d8783e6a236079c1205ddeccb",
        "named_in_results": True,
        "verified": False,
        "qualification_eligible": False,
        "characterization": deepcopy(supervisor.VERSIONS["2"]["characterization"]),
    },
}

validate = supervisor.validate


def _current(part: Element) -> Element:
    return replace(part, manifest={**part.manifest, "version": "2"})


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    return supervisor.emit(_current(part), index, fault)


def guards(part: Element, index: int) -> list[dict]:
    return supervisor.guards(_current(part), index)
