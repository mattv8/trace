"""Compare simulation connectivity with the generated PCB."""

from pathlib import Path

import sexpdata


def _children(node, tag):
    return [item for item in node if isinstance(item, list) and item and str(item[0]) == tag]


def board_parity(design: dict, board: Path) -> list[dict]:
    """Return blocking findings for missing or inconsistent PCB connectivity."""
    try:
        root = sexpdata.loads(board.read_text())
        if not isinstance(root, list) or not root or str(root[0]) != "kicad_pcb":
            raise ValueError("invalid board")
        expected = {}
        for component in design["components"]:
            ref = component["ref"]
            if ref in expected or not isinstance(component["pins"], dict):
                raise ValueError("invalid components")
            expected[ref] = component["pins"]
        nets = {}
        for net in _children(root, "net"):
            if len(net) != 3 or net[1] in nets or not isinstance(net[2], str):
                raise ValueError("invalid net table")
            nets[net[1]] = net[2]
        seen = {}
        net_pads = {}
        no_connects = []
        mismatched = False
        for footprint in _children(root, "footprint"):
            refs = [item[2] for item in _children(footprint, "property")
                    if len(item) >= 3 and item[1] == "Reference"]
            if not refs:
                refs = [item[2] for item in _children(footprint, "fp_text")
                        if len(item) >= 3 and str(item[1]) == "reference"]
            if not refs and len(footprint) > 1 and isinstance(footprint[1], str):
                prefix = "SCHEMATIC-REVIEW-ONLY:"
                if footprint[1].startswith(prefix):
                    refs = [footprint[1][len(prefix):]]
            if len(refs) != 1 or refs[0] in seen or refs[0] not in expected:
                mismatched = True
                continue
            ref = refs[0]
            seen[ref] = set()
            for pad in _children(footprint, "pad"):
                if len(pad) < 2 or not isinstance(pad[1], str):
                    raise ValueError("invalid pad")
                number = pad[1]
                assignments = _children(pad, "net")
                if len(assignments) > 1:
                    raise ValueError("invalid pad net")
                actual = ""
                if assignments:
                    assignment = assignments[0]
                    if len(assignment) == 2 and isinstance(assignment[1], str) and assignment[1]:
                        actual = assignment[1]
                        if nets and actual not in nets.values():
                            raise ValueError("invalid pad net")
                    elif (len(assignment) == 3 and isinstance(assignment[2], str) and assignment[2]
                          and assignment[1] in nets and nets[assignment[1]] == assignment[2]):
                        actual = assignment[2]
                    else:
                        raise ValueError("invalid pad net")
                if not number:
                    mismatched |= bool(actual)
                    continue
                if actual:
                    net_pads.setdefault(actual, set()).add((ref, number))
                seen[ref].add(number)
                if number not in expected[ref]:
                    mismatched = True
                    continue
                wanted = expected[ref][number]
                if wanted == "":
                    mismatched |= actual not in ("", f"unconnected-({ref}-Pad{number})")
                    if actual:
                        no_connects.append((actual, (ref, number)))
                else:
                    mismatched |= actual != wanted
        mismatched |= set(seen) != set(expected)
        mismatched |= any(set(pins) != seen.get(ref, set()) for ref, pins in expected.items())
        mismatched |= any(net_pads[net] != {pad} for net, pad in no_connects)
        if mismatched:
            return [{"severity": "error", "code": "simulation_parity_mismatch",
                     "message": "PCB pad connectivity does not match the simulation design."}]
        return []
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, IndexError,
            sexpdata.ExpectClosingBracket, sexpdata.ExpectNothing):
        return [{"severity": "error", "code": "simulation_parity_unavailable",
                 "message": "PCB connectivity could not be verified against the simulation design."}]
