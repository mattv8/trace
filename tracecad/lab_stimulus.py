"""Find the stored pin trace a Lab run names, and the firmware evidence records that declare it."""

from . import lab_evidence
from .evidence import StimulusInput
from .lab_evidence import UnreadablePinTrace
from .pintrace import PinTrace
from .store import Store


def stimulus_for(store: Store, name: str, sha256: str) -> tuple[PinTrace, StimulusInput]:
    if not lab_evidence.is_digest(sha256):
        raise ValueError("--pin-trace must be 64 lowercase hexadecimal characters")
    declarations = _declarations(store, name, sha256)
    if not declarations:
        raise ValueError(f"No stored firmware evidence record names pin trace {sha256}.")
    if len(declarations) > 1:
        raise ValueError(f"Stored firmware evidence records name pin trace {sha256} with different declarations.")
    return _trace(store, name, sha256), declarations[0]


def _declarations(store: Store, name: str, sha256: str) -> list[StimulusInput]:
    unique = {}
    for record in lab_evidence.stored_records(store, name):
        if any(scenario.pin_trace_sha256 == sha256 for scenario in record.scenarios):
            declared = StimulusInput(method=record.method, sha256=sha256, interventions=record.interventions)
            unique[declared.model_dump_json()] = declared
    return list(unique.values())


def _trace(store: Store, name: str, sha256: str) -> PinTrace:
    try:
        return lab_evidence.read_pin_trace(store, name, sha256)
    except FileNotFoundError:
        raise ValueError(f"Stored pin trace {sha256} is missing.") from None
    except UnreadablePinTrace as error:
        raise ValueError(f"Stored pin trace {sha256} is unreadable: {error}.") from None
