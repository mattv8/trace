"""Compose edits before submitting one unpublished board to the native worker."""

import tempfile
from collections import Counter
from copy import deepcopy
from pathlib import Path

from . import artwork as artwork_tools
from . import board_import
from .artwork import inspect_artwork
from .enclosure import report as fit_report
from .engine import Design, generate, generate_route_candidate
from .pcb import _footprint
from .repair import repair
from .store import RevisionConflict


def _changes(original, proposed, before, after):
    locations = {part["ref"]: (part["x"], part["y"], part.get("rotation", 0)) for part in original["components"]}
    moved = [part["ref"] for part in proposed["components"]
             if locations[part["ref"]] != (part["x"], part["y"], part.get("rotation", 0))]

    def pieces(copper):
        return Counter(tuple(row) for key in ("segments", "vias") for row in copper[key])

    old, new = pieces(before), pieces(after)
    removed, added = old - new, new - old
    return {"moved": moved, "nets": sorted({piece[0] for piece in removed + added}),
            "removed": list(removed.elements()), "added": list(added.elements())}


def _expected_artwork(base, design, refs):
    expected = deepcopy(base)
    parts = board_import._parts(expected)
    for component in design["components"]:
        ref = component["ref"]
        if ref not in refs:
            continue
        edits = [edit for edit in design.get("artwork") or [] if edit["ref"] == ref]
        node = _footprint(component, design.get("project_footprints"))
        desired = artwork_tools.apply_artwork(node, edits)
        source_marks = list(artwork_tools._marks(desired))
        stored_marks = list(artwork_tools._marks(parts[ref]))
        if len(source_marks) != len(stored_marks):
            raise ValueError(f"{ref}: footprint artwork changed")
        for (source, info), (stored, old_info) in zip(source_marks, stored_marks):
            if info["kind"] != old_info["kind"] or info["layer"] != old_info["layer"]:
                raise ValueError(f"{ref}: footprint artwork changed")
            fields = ("at",) if info["kind"] == "fp_text" else ("start", "end")
            for field in fields:
                artwork_tools._item(stored, field)[1:3] = artwork_tools._item(source, field)[1:3]
    return expected


def _propose(store, jobs, project, *, board, routing, nets, area, artwork, housing):
    original, revision, name = project["design"], project["revision"], project["name"]
    design = deepcopy(original)
    if area is not None and not nets:
        raise ValueError("A repair area needs selected nets")
    if routing is not None and (board is not None or not nets):
        raise ValueError("Supply starting copper only for a selected-net repair without an import")
    if board is None and nets is None and artwork is None and housing is None:
        raise ValueError("Supply a board, nets, artwork or enclosure")
    source = store.source(name, revision) / "board.kicad_pcb"
    base = board_import.parse(source.read_text())
    before = board_import.copper(base) if design["layers"] == 4 else {"segments": [], "vias": []}
    if board is not None:
        edited = board_import.parse(board)
        try:
            routing = board_import.import_board(design, base, edited)
        except ValueError:
            # Files can also contain KiCad's normalized, zone-filled copy of this revision.
            filled = jobs.filled_board(name, revision)
            if filled is None:
                if "(generator \"pcbnew\"" in board or "(generator pcbnew" in board:
                    raise ValueError("Run pcb_validate on the base revision first. Use its filled board as the KiCad starting file.") from None
                raise
            design = deepcopy(original)
            routing = board_import.import_board(design, board_import.parse(filled.read_text()), edited)
    if artwork is not None:
        design["artwork"] = artwork or None
    if housing is not None:
        design["enclosure"] = housing or None
    Design.model_validate(design)
    if nets is not None:
        proposal = repair(design, before if routing is None else routing, nets, area)
        if proposal["findings"]:
            return {"status": "rejected", "findings": proposal["findings"]}
        routing = proposal["routing"]
    if routing is None and design.get("routing"):
        # A previous ordinary save may have left a stale stamp and emitted automatic copper instead.
        routing = before if any(f["code"] == "routing_stale" for f in project["findings"]) else design["routing"]
    with tempfile.TemporaryDirectory(prefix="trace-edit-") as temporary:
        directory = Path(temporary)
        if artwork is not None:
            original_dir = directory / "original"
            original_dir.mkdir()
            generate(original, original_dir)
            reconstructed = board_import.parse((original_dir / "board.kicad_pcb").read_text())
            board_import.verify_geometry(base, reconstructed, set())
        findings = (generate_route_candidate(design, routing, directory) if routing is not None
                    else generate(design, directory))
        if any(item["severity"] == "error" for item in findings):
            return {"status": "rejected", "findings": findings}
        generated = board_import.parse((directory / "board.kicad_pcb").read_text())
        altered = set()
        if artwork is not None:
            altered.update(edit["ref"] for edit in original.get("artwork") or [])
            altered.update(edit["ref"] for edit in artwork)
        expected = _expected_artwork(base, design, altered) if altered else base
        board_import.verify_geometry(expected, generated, altered)
        after = board_import.copper(generated) if design["layers"] == 4 else before
        if board is not None or nets is not None:
            board_import.verify(design, generated, routing)
        elif before != after:
            raise ValueError("The edit would change copper")
        changes = _changes(original, design, before, after)
        if nets and board is None:
            fixed = {piece[0] for key in ("segments", "vias") for piece in before[key]} - set(nets)
            if changed := fixed.intersection(changes["nets"]):
                raise ValueError("Starting copper changes unselected nets: " + ", ".join(sorted(changed)))
        changes["artwork"] = sorted(altered)
        changes["enclosure"] = design.get("enclosure") != original.get("enclosure")
        return jobs.submit_route_candidate(name, revision, directory, changes=changes, generation_findings=findings)


def register_tools(expose, store, jobs):
    @expose
    def pcb_artwork(name: str, ref: str, revision: str | None = None) -> dict:
        """Read the source footprint's local silk marks (mm), identities and package/device documents."""
        project = store.inspect(name, revision)
        return {**inspect_artwork(project["design"], ref), "revision": project["revision"]}

    @expose
    def pcb_fit(name: str, revision: str | None = None, enclosure: dict | None = None) -> dict:
        """Check the saved or supplied enclosure boxes; unknown_refs lack body dimensions. Z up, mm."""
        project = store.inspect(name, revision)
        design = project["design"]
        if enclosure is not None:
            design = {**design, "enclosure": enclosure}
        if design.get("enclosure") is None:
            raise ValueError("Supply an enclosure as described in design_schema")
        Design.model_validate(design)
        return {"revision": project["revision"], **fit_report(design)}

    @expose
    def pcb_edit_check(name: str, expected: str, board: str | None = None, routing: dict | None = None,
                       nets: list[str] | None = None, area: list[float] | None = None,
                       artwork: list[dict] | None = None, enclosure: dict | None = None) -> dict:
        """Check edits together without saving. Follow job_status then pcb_route_apply only when ready.

        board is a Trace four-layer .kicad_pcb as text, with placements and fixed-size tracks/vias edited.
        nets replaces only those entire nets on the imported, supplied or saved routing, even above 300 pads.
        Optional area [left,top,right,bottom] in mm must contain them. artwork replaces local corrections
        using pcb_artwork identities; [] clears. enclosure replaces the fit model; {} clears.
        """
        project = store.inspect(name)
        if project["revision"] != expected:
            raise RevisionConflict("revision conflict")
        try:
            return _propose(store, jobs, project, board=board, routing=routing, nets=nets, area=area,
                            artwork=artwork, housing=enclosure)
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError, StopIteration) as error:
            return {"status": "rejected", "findings": [{"severity": "error", "code": "unsupported_edit",
                                                        "message": str(error)[:1024] or "Malformed board data"}]}
