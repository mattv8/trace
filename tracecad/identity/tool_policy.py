"""Default-deny capability map for hosted MCP tools.

A tool absent from HOSTED_TOOLS is not exposed to hosted accounts. A capability of None
means the tool touches no project and only needs an authenticated request principal.
Every other value is checked against the named project for the current request.
"""

import functools
import inspect

from anyio import CapacityLimiter, to_thread

from .context import require
from .policy import authorize

_CHECKERS = CapacityLimiter(4)  # The account database may be slow, and an async tool runs on the server's event loop.

HOSTED_TOOLS: dict[str, str | None] = {
    "project_list": None,
    "project_archive": "share",
    "workspace_status": None,
    "design_schema": None,
    "project_create": None,
    "project_evidence": "write",
    "project_rules": "write",
    "pcb_silkscreen": "write",
    "pcb_footprints": "write",
    "project_inspect": "read",
    "project_review": "read",
    "release_decisions": "read",
    "release_decide": "write",
    "release_withdraw": "write",
    "project_notes": "read",
    "project_note": "write",
    "project_note_remove": "write",
    "system_notes": None,
    "system_notes_save": None,
    "project_snapshot": "read",
    "project_git_snapshot": "read",
    "project_diff": "read",
    "project_restore": "write",
    "project_record": "write",
    "schematic_read": "read",
    "schematic_apply": "write",
    "schematic_trace_net": "read",
    "schematic_validate": "run",
    "pcb_validate": "run",
    "pcb_read": "read",
    "pcb_capabilities": None,
    "footprint_geometry": None,
    "pcb_geometry": "read",
    "pcb_artwork": "read",
    "pcb_fit": "read",
    "pcb_edit_check": "write",
    "pcb_board": "write",
    "pcb_fabrication": "write",
    "pcb_route_export": "read",
    "pcb_place": "write",
    "pcb_route": "write",
    "pcb_route_check": "write",
    "pcb_route_apply": "write",
    "pcb_arrange": "write",
    "component_lookup": None,
    "component_search": None,
    "component_inspect": None,
    "component_verify": None,
    "lab_inspect": "read",
    "lab_run": "run",
    "lab_run_status": "read",
    "lab_run_stop": "run",
    "lab_limit": "run",
    "lab_fields": "read",
    "lab_fields_run": "run",
    "lab_fields_batch": "run",
    "lab_fields_batch_status": "read",
    "firmware_capabilities": "read",
    "firmware_storage": "read",
    "firmware_storage_clear": "write",
    "firmware_chips": "read",
    "firmware_declare": "write",
    "firmware_register": "write",
    "firmware_build": "write",
    "firmware_upload_prepare": "write",
    "firmware_reuse": "write",
    "firmware_scenario": "write",
    "firmware_record": "run",
    "firmware_run": "run",
    "firmware_couple": "run",
    "firmware_network": "run",
    "firmware_status": "read",
    "firmware_trace": "read",
    "firmware_serial": "run",
    "firmware_results": "read",
    "firmware_qualification": "read",
    "simulation_run": "run",
    "simulation_capabilities": None,
    "simulation_inspect": "read",
    "diagnostic_suite_read": "read",
    "diagnostic_suite_history": "read",
    "diagnostic_suite_apply": "write",
    "diagnostic_suite_copy": "write",
    "diagnostic_suite_restore": "write",
    "model_search": None,
    "model_inspect": None,  # A named project is checked in authorize_call through OPTIONAL_PROJECT.
    "model_bind": "write",
    "testbench_apply": "write",
    "simulation_compile": "run",
    "simulation_submit": "run",
    "simulation_campaign_create": "write",
    "simulation_campaign_run": "run",
    "simulation_campaign_batch": "run",
    "simulation_campaign_status": "read",
    "simulation_result": "read",
    "simulation_compare": "read",
    "simulation_qualify": "run",
    "preview_generate": "run",
    "manufacturing_export": "run",
    "job_status": "read",
    "job_retry": "write",
    "preview_open": "read",
}


OPTIONAL_PROJECT = {"model_inspect": "read"}  # Tools whose project name is optional; checked whenever it is given.


def authorize_call(tool_name: str, arguments: dict) -> None:
    """Decide one tool call for the request-bound principal; raises when refused."""
    if tool_name not in HOSTED_TOOLS:
        raise PermissionError("tool is not available to hosted accounts")
    capability = HOSTED_TOOLS[tool_name]
    if capability is None:
        require()
        name = arguments.get("name")
        if tool_name in OPTIONAL_PROJECT and name is not None:
            if not isinstance(name, str):
                raise TypeError("project name must be a string")
            authorize(name, OPTIONAL_PROJECT[tool_name])
        return
    name = arguments.get("name")
    if not isinstance(name, str):
        raise TypeError("project name is required")
    if tool_name == "firmware_storage_clear":
        authorize(name, capability, archived_owner=True)
    else:
        authorize(name, capability)
    source = arguments.get("from_project")
    if tool_name == "firmware_reuse" and source is not None and source != name:
        if not isinstance(source, str):
            raise TypeError("source project name must be a string")
        try:
            authorize(source, "run")
        except (PermissionError, FileNotFoundError) as error:
            from tracecad.firmware.refusals import Refusal

            raise Refusal("source-unavailable", "source project not found or inaccessible") from error


def guard(tool_name: str, function):
    """Wrap a tool so each call is authorized before its body runs, keeping the signature."""
    signature = inspect.signature(function)

    if inspect.iscoroutinefunction(function):

        @functools.wraps(function)
        async def guarded_async(*args, **kwargs):
            arguments = dict(signature.bind(*args, **kwargs).arguments)
            await to_thread.run_sync(authorize_call, tool_name, arguments, limiter=_CHECKERS)
            return await function(*args, **kwargs)

        return guarded_async

    @functools.wraps(function)
    def guarded(*args, **kwargs):
        authorize_call(tool_name, dict(signature.bind(*args, **kwargs).arguments))
        return function(*args, **kwargs)

    return guarded
