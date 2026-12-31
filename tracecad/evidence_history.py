"""Describe where evidence was last resolved in publication order, not what it descends from."""

from dataclasses import dataclass
from itertools import chain

from .sim.parity import _natural
from .store import SOURCE_FILES, UNREVIEWED_KEYS


@dataclass(frozen=True)
class Changes:
    """Differences between a resolved design and the current design."""

    added: list[str]
    removed: list[str]
    changed: list[str]
    other: list[str]
    generated: bool


@dataclass(frozen=True)
class Resolution:
    """Where a record was last resolved and what changed since."""

    revision: str
    same_text: bool
    changes: Changes


def _records(design):
    result = {}
    records = design.get("evidence")
    for record in records if isinstance(records, list) else []:
        if isinstance(record, dict) and isinstance(record.get("id"), str):
            identifier = record["id"]
            if identifier in result and result[identifier] != record:
                result[identifier] = None
            else:
                result.setdefault(identifier, record)
    return result


def _signature(record):
    return tuple(record.get(key) for key in ("category", "text", "source", "result"))


def _components(design):
    components = design.get("components")
    return {part["ref"]: part for part in (components if isinstance(components, list) else [])
            if isinstance(part, dict) and isinstance(part.get("ref"), str)}


def _changes(current, prior, current_digests, prior_digests):
    now = _components(current)
    then = _components(prior)
    missing = object()
    shared = now.keys() & then.keys()
    other = {key for key in current.keys() | prior.keys()
             if key not in UNREVIEWED_KEYS and key != "components" and current.get(key, missing) != prior.get(key, missing)}
    if any(now[ref].get("non_programmable", missing) != then[ref].get("non_programmable", missing) for ref in shared):
        other.add("non_programmable")
    return Changes(
        sorted(now.keys() - then.keys(), key=_natural),
        sorted(then.keys() - now.keys(), key=_natural),
        sorted((ref for ref in shared
                if {k: v for k, v in now[ref].items() if k != "non_programmable"}
                != {k: v for k, v in then[ref].items() if k != "non_programmable"}), key=_natural),
        sorted(other),
        any(current_digests.get(name) != prior_digests.get(name) for name in SOURCE_FILES if name != "design.json"),
    )


def resolutions(designs) -> tuple[dict[str, Resolution], bool]:
    """Find records last resolved in publication order, not what a revision descends from.

    A resolution is the first revision in the last unbroken run with the same category,
    text and source: the design the reviewer saw. The boolean says whether the history
    needed to settle every record was readable and unambiguous.
    """
    entries = iter(designs)
    first = next(entries, None)
    if first is None or not first[1]:
        return {}, False
    _, current, digests = first
    current_records = _records(current)
    records = {identifier: record for identifier, record in current_records.items() if record is not None}
    pending = set(records)
    runs = {}
    found = {}
    changes_by_revision = {}
    complete = len(records) == len(current_records)

    def finish(identifier):
        resolved_revision, design, old_digests, signature = runs.pop(identifier)
        if resolved_revision not in changes_by_revision:
            changes_by_revision[resolved_revision] = _changes(current, design, digests, old_digests)
        changes = changes_by_revision[resolved_revision]
        found[identifier] = Resolution(
            resolved_revision, signature == _signature(records[identifier]),
            Changes(changes.added.copy(), changes.removed.copy(), changes.changed.copy(),
                    changes.other.copy(), changes.generated),
        )
        pending.remove(identifier)

    history = chain((first,), entries)
    while pending:
        entry = next(history, None)
        if entry is None:
            break
        revision, design, old_digests = entry
        if design is None:
            complete = False
            for identifier in list(runs):
                finish(identifier)
            continue
        old_records = _records(design)
        for identifier in list(pending):
            if identifier in old_records and old_records[identifier] is None:
                complete = False
                if identifier in runs:
                    finish(identifier)
                continue
            record = old_records.get(identifier)
            if identifier in runs:
                if record is not None and record.get("status") == "resolved" and _signature(record) == runs[identifier][3]:
                    runs[identifier] = revision, design, old_digests, runs[identifier][3]
                else:
                    finish(identifier)
            elif record is not None and record.get("status") == "resolved":
                runs[identifier] = revision, design, old_digests, _signature(record)
    for identifier in list(runs):
        finish(identifier)
    return found, complete
