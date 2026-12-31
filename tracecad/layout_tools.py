"""MCP tools for board layout guidance."""

from typing import Annotated, Literal

from pydantic import Strict

from .engine import FabricationProfile, FabricationScope, PcbwayChoices
from .identity import context


def register_tools(expose, store, jobs) -> None:
    @expose
    def pcb_fabrication(name: str, expected: str, profile: FabricationProfile, scope: FabricationScope,
                        vendor: str | None = None, pcbway: PcbwayChoices | None = None) -> dict:
        """Save the manufacturing target as a new project revision.

        Omitting pcbway or a field keeps existing PCBWay choices; null fields clear them and values replace them.
        Changing the profile drops existing PCBWay choices.
        """
        from . import fabrication

        return fabrication.save_target(store, jobs, name, expected, profile, scope, vendor, pcbway)

    @expose
    def pcb_capabilities() -> dict:
        """Read this before you place or route: Trace's copper rules (track widths, clearances, vias, board edge, which
        nets count as power, what each layer is for), the limits of its automatic router and of your own copper, and
        how many jobs may wait. Never probe for them with failing boards."""
        from . import jobs as job_limits
        from . import layout_geometry
        from .identity import accounting

        pending = ({"limit": accounting.PENDING_JOBS, "per": "account"} if context.current()
                   else {"limit": job_limits.PENDING_LIMIT, "per": "project"})
        return layout_geometry.rules(pending)

    @expose
    def footprint_geometry(footprints: list[str]) -> dict:
        """Pads, courtyard and keepouts of KiCad footprints (Library:Name, at most 32), in mm around the footprint's origin,
        unrotated. Use it to choose positions and to check pin numbers against the datasheet; there is no need to fetch
        KiCad's libraries. usable is false, with the reason, where Trace cannot take a footprint."""
        from . import layout_geometry

        if not 1 <= len(footprints) <= 32:
            raise ValueError("Provide between 1 and 32 footprints.")
        return {"footprints": [layout_geometry.footprint(identifier) for identifier in dict.fromkeys(footprints)]}

    @expose
    def pcb_geometry(name: str, revision: str | None = None, refs: list[str] | None = None,
                     include_copper: bool = False) -> dict:
        """Where a board's parts and pads are, in mm. Without refs: every part's position and courtyard, the keepouts, the
        nets that need copper, and whether the board is within the automatic router's limits; its findings say what else
        keeps it unrouted. With refs: those parts only, with each pad's centre, size and net, and what it blocks for
        other nets. Boxes are [left, top, right, bottom]. With include_copper, read tracks and vias from the saved native
        board, bound to its revision and board SHA-256."""
        from . import layout_geometry

        project = store.inspect(name, revision)
        result = {**layout_geometry.board(project["design"], refs), "revision": project["revision"]}
        if include_copper:
            result["copper"] = layout_geometry.copper(store.source(name, project["revision"]) / "board.kicad_pcb")
        return result

    @expose
    def pcb_board(name: str, expected: str, width: Annotated[float, Strict()] | None = None,
                  height: Annotated[float, Strict()] | None = None,
                  layers: Literal[2, 4] | None = None) -> dict:
        """Save a draft size in mm or layer count (2 or 4) immediately, without native checks. For a checked resize,
        use pcb_route_check and pcb_route_apply instead. Components keep their positions, so
        check the findings for parts that no longer fit. Copper you submitted yourself fits only the old size: check it
        again with pcb_route_check. A board with such copper cannot go to two layers."""
        changes = {key: value for key, value in (("width", width), ("height", height), ("layers", layers))
                   if value is not None}
        if not changes:
            raise ValueError("Provide a width, height or layers.")
        design = store.inspect(name, expected)["design"]
        if layers == 2 and design.get("routing"):
            raise ValueError("This board has its own copper, which needs four layers.")
        design.update(changes)
        return jobs.refreshed(store.save(design, expected))

    @expose
    def pcb_route_export(name: str, revision: str | None = None) -> dict:
        """Write a four-layer board as a Specctra DSN file for an external router such as FreeRouting, when Trace's own
        router does not take the board or cannot finish it. The file carries Trace's rules: track widths, clearances,
        vias, keepouts, the board edge and the GND plane. Copper the board already has is left out. Fix the design's
        error findings first, because pcb_route_check takes no board that has any. Save dsn to a file and route it on
        your computer. Supply any neckdown widths in the returned segments. The router may
        leave nets open or place vias of the same net too close together; follow pcb_route_check and the native checks.
        To turn FreeRouting's session file (SES) into segments and vias, divide its coordinates by its stated
        resolution and convert its stated unit to mm (divide by 1000 for micrometres). Negate y and skip zero-length
        segments from repeated points."""
        from . import router_exchange

        project = store.inspect(name, revision)
        return {"revision": project["revision"], "format": "specctra-dsn", "dsn": router_exchange.dsn(project["design"])}
