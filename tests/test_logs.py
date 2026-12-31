import asyncio
import io
import logging
import re
import socket
import subprocess
import sys
import threading
import time

import httpx
import pytest
import uvicorn

from tracecad.api import create_app
from tracecad.logs import (
    BLUE,
    RED,
    RESET,
    YELLOW,
    ColoredFormatter,
    RequestIdMiddleware,
    UvicornAccessFilter,
    configure_logging,
    request_id,
)
from tracecad.store import Store


@pytest.fixture(autouse=True)
def restore_logging():
    names = ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore",
             "urllib3", "sse_starlette", "python_multipart", "mcp")
    loggers = [logging.getLogger(), *(logging.getLogger(name) for name in names)]
    state = [(logger, logger.level, logger.handlers[:], logger.filters[:], logger.propagate) for logger in loggers]
    yield
    for logger, level, handlers, filters, propagate in state:
        logger.setLevel(level)
        logger.handlers = handlers
        logger.filters = filters
        logger.propagate = propagate


def test_colored_formatter_preserves_record_and_colors_each_traceback_line():
    formatter = ColoredFormatter()
    try:
        raise ValueError("problem")
    except ValueError:
        record = logging.LogRecord("example", logging.ERROR, __file__, 1, "FAILED %s", ("item",), sys.exc_info(),
                                   sinfo="stack one\nstack two")
    formatted = formatter.format(record)
    assert formatted.startswith(RED)
    assert f"{RED}FAILED{RESET}{RED}" in formatted
    assert all(line.startswith(RED) and line.endswith(RESET) for line in formatted.splitlines()[1:])
    assert record.exc_info is not None and record.stack_info == "stack one\nstack two"
    assert not hasattr(record, "request_id")
    assert formatter.format(logging.LogRecord("test", logging.DEBUG, "", 0, "debug", (), None)).startswith(BLUE)
    assert formatter.format(logging.LogRecord("test", logging.WARNING, "", 0, "warning", (), None)).startswith(YELLOW)


def test_github_redirect_credentials_never_reach_access_log():
    stream = io.StringIO()
    configure_logging(stream)
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "client", "GET",
        "/api/auth/github/callback?code=temporary&state=private", "1.1", 303,
    )
    assert "/api/auth/github/callback " in stream.getvalue()
    assert "temporary" not in stream.getvalue() and "private" not in stream.getvalue()


def test_setup_is_idempotent_and_quiets_payload_loggers(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    stream = io.StringIO()
    configure_logging(stream)
    configure_logging(stream)
    logging.getLogger("uvicorn.error").info("one message")
    assert stream.getvalue().count("one message") == 1
    assert len(logging.getLogger().handlers) == 1
    assert len([f for f in logging.getLogger("uvicorn.access").filters if isinstance(f, UvicornAccessFilter)]) == 1
    for name in ("httpx", "httpcore", "urllib3", "sse_starlette", "python_multipart"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("mcp").getEffectiveLevel() == logging.INFO


@pytest.mark.parametrize(("level", "expected"), [
    (None, {"info", "warning", "error", "critical"}),
    ("", {"info", "warning", "error", "critical"}),
    ("invalid", {"info", "warning", "error", "critical"}),
    ("10", {"info", "warning", "error", "critical"}),
    ("warn", {"info", "warning", "error", "critical"}),
    (" dEbUg ", {"debug", "info", "warning", "error", "critical"}),
    ("info", {"info", "warning", "error", "critical"}),
    ("warning", {"warning", "error", "critical"}),
    ("error", {"error", "critical"}),
    ("critical", {"critical"}),
])
def test_log_level_filters_actual_output(monkeypatch, level, expected):
    if level is None:
        monkeypatch.delenv("LOG_LEVEL", raising=False)
    else:
        monkeypatch.setenv("LOG_LEVEL", level)
    monkeypatch.setenv("TRACE_DEBUG", "1")
    stream = io.StringIO()
    configure_logging(stream)
    logger = logging.getLogger("tracecad.test")
    for name in ("debug", "info", "warning", "error", "critical"):
        getattr(logger, name)(f"message-{name}")
    output = stream.getvalue()
    for name in ("debug", "info", "warning", "error", "critical"):
        assert (f"message-{name}" in output) == (name in expected)


def test_error_level_filters_child_logger_output(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "ERROR")
    stream = io.StringIO()
    configure_logging(stream)
    logging.getLogger("mcp").info("mcp-info")
    logging.getLogger("httpx").warning("httpx-warning")
    logging.getLogger("httpx").error("httpx-error")
    assert "mcp-info" not in stream.getvalue()
    assert "httpx-warning" not in stream.getvalue()
    assert "httpx-error" in stream.getvalue()


def test_debug_level_emits_polling_as_debug(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "debug")
    stream = io.StringIO()
    configure_logging(stream)
    logging.getLogger("uvicorn.access").info(
        "%s %s %s %s %s", "client", "GET", "/api/health/ready", "1.1", 200
    )
    assert "DEBUG" in stream.getvalue()
    assert "/api/health/ready" in stream.getvalue()


@pytest.mark.parametrize(("method", "path", "status", "quiet"), [
    ("GET", "/api/health/ready?check=1", 200, True),
    ("GET", "/api/projects", 200, True),
    ("GET", "/api/projects/demo", 200, True),
    ("GET", "/api/projects/demo/firmware/runs/abc", 200, True),
    ("GET", "/api/projects/demo/firmware/runs/abc/trace", 200, True),
    ("GET", "/api/projects/demo/firmware/runs/abc/trace/extra", 200, False),
    ("GET", "/api/projects/demo/lab/results/abc/fields", 200, True),
    ("GET", "/api/projects/demo/lab/results/abc/impedance?net=GND", 200, True),
    ("GET", "/api/projects/demo/lab/runs", 200, True),
    ("GET", "/api/projects/demo/lab/runs/abc", 200, True),
    ("GET", "/api/projects/demo/lab/runs/abc", 404, False),
    ("POST", "/api/projects/demo/lab/runs/abc/stop", 200, False),
    ("GET", "/api/projects/demo/lab/results/abc/fields/data", 200, False),
    ("GET", "/api/projects/demo/lab/results/abc", 200, False),
    ("GET", "/api/projects/demo/lab/results/abc/fields", 404, False),
    ("POST", "/api/projects/demo/lab/results/abc/fields", 200, False),
    ("POST", "/api/projects/demo/lab/results/abc/impedance", 200, False),
    ("GET", "/api/projects/demo/", 200, False),
    ("GET", "/api/projects/demo", 404, False),
    ("GET", "/api/system-notes", 200, True),
    ("GET", "/api/system-notes/versions/1", 200, False),
    ("POST", "/api/system-notes", 200, False),
    ("POST", "/api/projects", 200, False),
])
@pytest.mark.parametrize("debug", [False, True])
def test_access_polling_rules(method, path, status, quiet, debug):
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s %s %s %s %s",
                               ("client", method, path, "1.1", status), None)
    assert UvicornAccessFilter(debug).filter(record) == (not quiet or debug)
    assert record.levelno == (logging.DEBUG if quiet and debug else logging.INFO)


def test_access_filter_tolerates_unexpected_args():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "unexpected", (), None)
    assert UvicornAccessFilter(False).filter(record)


def add_probe_route(app, path, endpoint):
    """Put the route before the web app, which answers every path when apps/web/dist exists."""
    app.add_api_route(path, endpoint)
    app.router.routes.insert(0, app.router.routes.pop())


def test_concurrent_request_ids_are_isolated_and_reset(tmp_path):
    app = create_app(Store(tmp_path), None)
    seen = []
    arrivals = []
    all_entered = asyncio.Event()

    async def probe():
        before = request_id.get()
        arrivals.append(before)
        if len(arrivals) == 4:
            all_entered.set()
        await asyncio.wait_for(all_entered.wait(), timeout=5)
        seen.append((before, request_id.get()))
        return {"id": before}

    add_probe_route(app, "/request-id", probe)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=RequestIdMiddleware(app)), base_url="http://localhost") as client:
            return await asyncio.gather(*(client.get("/request-id", headers={"x-request-id": "client"}) for _ in range(4)))

    responses = asyncio.run(run())
    ids = {response.json()["id"] for response in responses}
    assert len(ids) == 4
    assert all(re.fullmatch(r"[0-9a-f]{32}", value) for value in ids)
    assert all(before == after for before, after in seen)


def test_request_id_is_reset_after_the_request():
    seen = []

    async def app(scope, receive, send):
        seen.append(request_id.get())

    async def run():
        await RequestIdMiddleware(app)({"type": "http"}, None, None)
        return request_id.get()

    assert asyncio.run(run()) == "-"
    assert re.fullmatch(r"[0-9a-f]{32}", seen[0])


def test_real_uvicorn_logs_include_ids_for_rejected_and_crashed_requests(tmp_path, monkeypatch):
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    stream = io.StringIO()
    configure_logging(stream)
    app = create_app(Store(tmp_path), None)

    def crash():
        raise KeyError("boom")

    add_probe_route(app, "/crash", crash)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(RequestIdMiddleware(app), log_config=None, lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "uvicorn failed to start within 5 seconds"
        assert httpx.get(f"http://127.0.0.1:{port}/missing", headers={"host": "evil.example"}, trust_env=False).status_code == 400
        assert httpx.get(f"http://127.0.0.1:{port}/missing", trust_env=False).status_code == 404
        assert httpx.get(f"http://127.0.0.1:{port}/crash", trust_env=False).status_code == 500
        assert httpx.get(f"http://127.0.0.1:{port}/missing", trust_env=False).status_code == 404
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
    assert not thread.is_alive(), "uvicorn failed to stop within 5 seconds"
    lines = stream.getvalue().splitlines()
    access = [line for line in lines if "uvicorn.access" in line]
    ids = [re.search(r"request_id=([0-9a-f]{32})", line).group(1) for line in access]
    assert len(ids) == len(set(ids)) == 4
    traceback = next(line for line in lines if "in ASGI application" in line)
    assert f"request_id={ids[2]}" in traceback


def test_mcp_stdio_stdout_contains_no_logs(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_HOME", str(tmp_path))
    code = "import sys; from tracecad.cli import main; sys.argv=['tracecad', 'mcp']; main()"
    result = subprocess.run([sys.executable, "-c", code], input="", text=True, capture_output=True, timeout=15,
                            check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
