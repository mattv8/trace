"""Explicit, configured remote snapshot operations."""

import os
import re
from urllib.parse import urlsplit

import httpx

from tracecad.store import Store

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


def _configuration() -> tuple[str, str]:
    url = os.environ.get("TRACE_REMOTE_URL", "")
    token = os.environ.get("TRACE_REMOTE_TOKEN", "")
    try:
        parsed = urlsplit(url)
        port = parsed.port
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and (parsed.scheme == "https" or parsed.hostname in {"localhost", "127.0.0.1", "::1"})
            and parsed.username is None
            and parsed.password is None
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and (port is None or 0 < port <= 65535)
            and bool(token)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Invalid remote configuration")
    return url.rstrip("/"), token


def _request(method: str, path: str, payload: dict | None = None) -> dict:
    url, token = _configuration()
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=30) as client:
        response = client.request(
            method, url + path, headers={"Authorization": f"Bearer {token}"}, json=payload
        )
        response.raise_for_status()
        result = response.json()
    if not isinstance(result, dict):
        raise TypeError("Invalid remote response")
    return result


def push(store: Store, name: str, expected: str | None) -> dict:
    if not isinstance(name, str) or not SLUG.fullmatch(name):
        raise ValueError("Invalid project name")
    _configuration()
    design = store.inspect(name)["design"]
    return _request("POST", "/api/snapshots", {"design": design, "expected": expected})


def get_remote(name: str) -> dict:
    if not isinstance(name, str) or not SLUG.fullmatch(name):
        raise ValueError("Invalid project name")
    return _request("GET", f"/api/projects/{name}")
