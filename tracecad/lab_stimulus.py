"""Find the stored pin trace a Lab run names, and the firmware evidence records that declare it."""

from . import lab_evidence
from .evidence import FAULT_ACTIONS, Scenario, StimulusInput, has_profile_markers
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


def fault_stimulus_for(store: Store, name: str, sha256: str, *,
                       scenario_id: str | None = None) -> tuple[PinTrace, StimulusInput, Scenario]:
    """Resolve the one scenario which names this trace, including in multi-case records."""
    if not lab_evidence.is_digest(sha256):
        raise ValueError("--pin-trace must be 64 lowercase hexadecimal characters")
    trace = _trace(store, name, sha256)
    matches = {}
    for record in lab_evidence.stored_records(store, name):
        if (has_profile_markers(record)
                and any(scenario.pin_trace_sha256 == sha256 for scenario in record.scenarios)):
            raise ValueError("Acceptance profile evidence cannot be used for legacy replay.")
        selected = [scenario for scenario in record.scenarios if scenario.pin_trace_sha256 == sha256
                    and (scenario_id is None or scenario.id == scenario_id)]
        if len(selected) > 1:
            raise ValueError("Fault scenario binding is ambiguous.")
        if selected:
            scenario = selected[0]
            other_actions = {f"{item.id}-fault-0-{FAULT_ACTIONS[item.id]}" for item in record.scenarios
                             if item.id != scenario.id and item.id in FAULT_ACTIONS}
            interventions = [item for item in record.interventions
                             if item in trace.interventions or item.id not in other_actions]
            declared = StimulusInput(method=record.method, sha256=sha256, interventions=interventions)
            matches[scenario.model_dump_json(), declared.model_dump_json()] = (declared, scenario)
    if len(matches) != 1:
        raise ValueError("Fault scenario binding is missing or ambiguous.")
    declared, scenario = next(iter(matches.values()))
    return trace, declared, scenario


def _declarations(store: Store, name: str, sha256: str) -> list[StimulusInput]:
    unique = {}
    for record in lab_evidence.stored_records(store, name):
        if any(scenario.pin_trace_sha256 == sha256 for scenario in record.scenarios):
            if has_profile_markers(record):
                raise ValueError("Acceptance profile evidence cannot be used for legacy replay.")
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
