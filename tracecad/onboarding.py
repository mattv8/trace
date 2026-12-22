"""Secret-safe onboarding metadata shared by HTTP and MCP."""

import os
import shutil
from pathlib import Path
from urllib.parse import urlsplit


def sanitize_base_url(raw: str | None) -> str:
    if not raw or not raw.strip():
        return ""
    try:
        parsed = urlsplit(raw.strip())
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or (parsed.port is not None and not 0 < parsed.port <= 65535)
        ):
            return ""
    except ValueError:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def detect_local_tools() -> dict[str, bool]:
    kicad_cmd = os.environ.get("KICAD_CLI", "kicad-cli")
    return {"kicad_cli": shutil.which(kicad_cmd) is not None, "ngspice": shutil.which("ngspice") is not None}


def safe_project_count(store: object) -> int | None:
    try:
        return len(store.list())
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def safe_store_initialized(root: object, project_count: int | None) -> bool:
    if not isinstance(root, Path):
        return project_count is not None
    try:
        return root.is_dir()
    except OSError:
        return False


def api_onboarding_payload(store: object, token: str | None) -> dict[str, object]:
    http_mcp_enabled = bool(token)
    return {
        "mode": "hosted" if http_mcp_enabled else "local",
        "http_mcp_enabled": http_mcp_enabled,
        "mcp_path": "/mcp",
        "public_url": sanitize_base_url(os.environ.get("TRACE_PUBLIC_URL")),
        "project_count": safe_project_count(store),
        "tools": detect_local_tools(),
    }


def mcp_workspace_status(store: object, *, hosted: bool) -> dict[str, object]:
    raw_base = os.environ.get("TRACE_PUBLIC_URL") if hosted else os.environ.get("TRACE_URL")
    project_count = safe_project_count(store)
    root = getattr(store, "root", None)
    return {
        "transport": "http" if hosted else "stdio",
        "project_count": project_count,
        "preview_base_url": sanitize_base_url(raw_base) or "http://127.0.0.1:8300",
        "store_initialized": safe_store_initialized(root, project_count),
        "tools": detect_local_tools(),
    }
