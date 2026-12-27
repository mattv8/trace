"""Compare simulation connectivity with the generated PCB."""

import re
from pathlib import Path

import sexpdata

SHOWN_DIFFERENCES = 5
SHOWN_PADS = 30
UNLISTED_PADS = "unlisted_pads"


def _children(node, tag):
    return [item for item in node if isinstance(item, list) and item and str(item[0]) == tag]


def _design_pins(design: dict) -> dict[str, dict[str, str]]:
    pins = {}
    for component in design["components"]:
        ref = component["ref"]
        if ref in pins or not isinstance(component["pins"], dict):
            raise ValueError("invalid components")
        pins[ref] = component["pins"]
    return pins


def _net_table(root: list) -> dict:
    nets = {}
    for net in _children(root, "net"):
        if len(net) != 3 or net[1] in nets or not isinstance(net[2], str):
            raise ValueError("invalid net table")
        nets[net[1]] = net[2]
    return nets


def _reference(footprint: list) -> str | None:
    refs = [item[2] for item in _children(footprint, "property")
            if len(item) >= 3 and item[1] == "Reference"]
    if not refs:
        refs = [item[2] for item in _children(footprint, "fp_text")
                if len(item) >= 3 and str(item[1]) == "reference"]
    if not refs and len(footprint) > 1 and isinstance(footprint[1], str):
        prefix = "SCHEMATIC-REVIEW-ONLY:"
        if footprint[1].startswith(prefix):
            refs = [footprint[1][len(prefix):]]
    return refs[0] if len(refs) == 1 else None


def _pad_net(pad: list, nets: dict) -> str:
    """The pad's net, or an empty string. KiCad writes a net's number and name, or its name alone."""
    assignments = _children(pad, "net")
    if not assignments:
        return ""
    if len(assignments) == 1:
        assignment = assignments[0]
        if len(assignment) == 2 and isinstance(assignment[1], str) and assignment[1]:
            if not nets or assignment[1] in nets.values():
                return assignment[1]
        elif (len(assignment) == 3 and isinstance(assignment[2], str) and assignment[2]
              and assignment[1] in nets and nets[assignment[1]] == assignment[2]):
            return assignment[2]
    raise ValueError("invalid pad net")


def _connection(net: str) -> str:
    return f"on {net}" if net else "unconnected"


def _shorten(items: list[str], limit: int) -> list[str]:
    return items if len(items) <= limit else [*items[:limit], f"and {len(items) - limit} more"]


def _natural(name: str) -> tuple[list, str]:
    """Sort key that puts 9 before 10, and always 04 before 4."""
    return [int(part) if part.isdecimal() else part for part in re.split(r"(\d+)", name)], name


def _pad_names(pads) -> str:
    return ", ".join(_shorten(sorted(pads, key=_natural), SHOWN_PADS))


def _unlisted_pads(ref: str, pads: list[str]) -> dict:
    return {"severity": "warning", "code": UNLISTED_PADS, "ref": ref,
            "message": f"{ref} has pads that the design does not list: {_pad_names(pads)}. They are unconnected; "
                       "give each an empty net if that is intended."}


def _compare(expected: dict[str, dict[str, str]], root: list) -> tuple[list[str], list[dict]]:
    """Where the board connects pads differently, and a finding per part with unconnected pads the design does not list."""
    nets = _net_table(root)
    differences, unlisted, seen, pads_on, no_connects = [], {}, {}, {}, []
    for footprint in _children(root, "footprint"):
        ref = _reference(footprint)
        if ref is None:
            differences.append("a footprint has no clear reference")
            continue
        if ref in seen or ref not in expected:
            differences.append(f"{ref} is on the board twice" if ref in seen else f"{ref} is not in the design")
            continue
        seen[ref] = set()
        for pad in _children(footprint, "pad"):
            if len(pad) < 2 or not isinstance(pad[1], str):
                raise ValueError("invalid pad")
            number, actual = pad[1], _pad_net(pad, nets)
            pads_on[actual] = pads_on.get(actual, 0) + 1
            if not number:
                if actual:
                    differences.append(f"{ref} has an unnumbered pad on {actual}")
                continue
            if number not in expected[ref]:
                unlisted.setdefault(ref, {}).setdefault(number, set()).add(actual)
                continue
            seen[ref].add(number)
            wanted = expected[ref][number]
            open_net = f"unconnected-({ref}-Pad{number})"
            if actual == open_net or re.fullmatch(re.escape(open_net) + r"_[1-9][0-9]*", actual):
                no_connects.append((actual, ref, number))
                actual = ""
            if actual != wanted:
                differences.append(f"{ref}.{number} is {_connection(actual)}, not {_connection(wanted)}")
    for ref, pins in expected.items():
        missing = [pin for pin in pins if pin not in seen.get(ref, set())]
        if ref not in seen:
            differences.append(f"{ref} is missing")
        elif missing:
            differences.append(f"{ref} has no pad {_pad_names(missing)}")
    differences.extend(f"{ref}.{number} is not the only pad on {net}"
                       for net, ref, number in no_connects if pads_on[net] != 1)
    findings = []
    for ref in sorted(unlisted, key=_natural):
        pads = unlisted[ref]
        differences.extend(f"{ref}.{number} is on {net}, but the design does not list it"
                           for number, found in pads.items() for net in found if net)
        if unconnected := [number for number, found in pads.items() if found == {""}]:
            findings.append(_unlisted_pads(ref, unconnected))
    return sorted(set(differences)), findings


def board_parity(design: dict, board: Path) -> list[dict]:
    """Return an error if the PCB's connectivity is missing or differs, and a warning per part with unlisted pads."""
    try:
        root = sexpdata.loads(board.read_text())
        if not isinstance(root, list) or not root or str(root[0]) != "kicad_pcb":
            raise ValueError("invalid board")
        differences, unlisted = _compare(_design_pins(design), root)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, IndexError,
            sexpdata.ExpectClosingBracket, sexpdata.ExpectNothing):
        return [{"severity": "error", "code": "simulation_parity_unavailable",
                 "message": "PCB connectivity could not be verified against the simulation design."}]
    if not differences:
        return unlisted
    return [{"severity": "error", "code": "simulation_parity_mismatch",
             "message": f"The PCB does not match the simulation design: {'; '.join(_shorten(differences, SHOWN_DIFFERENCES))}."},
            *unlisted]
