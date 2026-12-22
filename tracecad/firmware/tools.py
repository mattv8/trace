"""MCP bindings for revision-bound firmware lab operations."""

from .service import Lab


def register_tools(expose, store, *, hosted: bool) -> None:
    lab = Lab(store, "hosted" if hosted else "local")

    def expose_firmware(function):
        return expose(function, threaded=hosted)

    @expose_firmware
    def firmware_capabilities(name: str, revision: str | None = None) -> dict:
        """Inspect MCU inventory, assignments, scenarios and recent runs for a project revision."""
        return lab.capabilities(name, revision)

    @expose_firmware
    def firmware_register(name: str, expected: str, ref: str, flash_b64: str) -> dict:
        """Assign a base64 raw flash image to an MCU at the current expected revision; ESP32 requires 4 MiB."""
        return lab.register(name, expected, ref, flash_b64)

    @expose_firmware
    def firmware_build(name: str, expected: str, ref: str, bootloader_b64: str,
                       partitions_b64: str, firmware_b64: str) -> dict:
        """Assemble and assign ESP32 flash from base64 bootloader, partition table and firmware bytes."""
        return lab.build(name, expected, ref, bootloader_b64, partitions_b64, firmware_b64)

    @expose_firmware
    def firmware_scenario(name: str, expected: str, ref: str, scenario: dict) -> dict:
        """Save a scenario: id, end_ns, inputs [{at_ns,gpio,level}], feedback
        [{output,input,delay_ns,inverted}], pulls {gpio:level}, and checks
        [{kind: pulse|quiet|level,gpio,level,min_ns?,max_ns?}]. Times are virtual ns."""
        return lab.scenario(name, expected, ref, scenario)

    @expose_firmware
    def firmware_run(name: str, expected: str, ref: str, scenario_id: str,
                     kind: str = "qualification", source_run: str | None = None) -> dict:
        """Queue a qualification run, or an experiment pinned to source_run; a separate worker executes it."""
        return lab.run(name, expected, ref, scenario_id, kind, source_run)

    @expose_firmware
    def firmware_status(name: str, run_id: str) -> dict:
        """Read a firmware run's status and provenance; queued runs need a separate worker."""
        return lab.status(name, run_id)

    @expose_firmware
    def firmware_trace(name: str, run_id: str, after: int = 0, limit: int = 512) -> dict:
        """Read a bounded page of virtual-time trace events; use next and more to continue."""
        return lab.trace(name, run_id, after, limit)

    @expose_firmware
    def firmware_results(name: str, run_id: str) -> dict:
        """Read a run's checks and status; unknown or incomplete results are not passing evidence."""
        return lab.results(name, run_id)

    @expose_firmware
    def firmware_qualification(name: str, revision: str | None = None) -> dict:
        """Evaluate firmware qualification for a revision; emulation is not physical hardware verification."""
        return lab.qualification(name, revision)
