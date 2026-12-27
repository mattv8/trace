"""Console logging and HTTP request correlation."""

import copy
import logging
import os
import re
import sys
from contextvars import ContextVar
from typing import TextIO
from uuid import uuid4

from starlette.types import ASGIApp, Receive, Scope, Send

BLUE = "\033[0;34m"
YELLOW = "\033[1;33m"
RED = "\033[0;31m"
BOLD_RED = "\033[1;31m"
RESET = "\033[0m"

request_id: ContextVar[str] = ContextVar("request_id", default="-")


class ColoredFormatter(logging.Formatter):
    FMT = "%(asctime)s | %(levelname)-8s | %(name)s | request_id=%(request_id)s | %(message)s"
    DATE_FMT = "%Y-%m-%d %H:%M:%S"
    KEYWORDS = (("ERROR", RED), ("FAILED", RED), ("CRITICAL", BOLD_RED),
                ("WARNING", YELLOW), ("WARN", YELLOW), ("Exception", RED))

    def format(self, record: logging.LogRecord) -> str:
        record = copy.copy(record)
        record.request_id = request_id.get()
        color = self.get_level_color(record.levelno)
        prefix = "" if color == RESET else color
        formatter = logging.Formatter(prefix + self.FMT + (RESET if prefix else ""), self.DATE_FMT)
        exc_info, exc_text, stack_info = record.exc_info, record.exc_text, record.stack_info
        record.exc_info = record.exc_text = record.stack_info = None
        message = formatter.format(record)
        for keyword, keyword_color in self.KEYWORDS:
            pattern = rf"\b{re.escape(keyword)}\b"
            message = re.sub(pattern, lambda match, c=keyword_color: f"{c}{match.group()}{RESET}{color}", message)
        if exc_info and not exc_text:
            exc_text = formatter.formatException(exc_info)
        for text in (exc_text, stack_info):
            if text:
                message += "\n" + "\n".join(f"{color}{line}{RESET}" for line in text.splitlines())
        return message

    @staticmethod
    def get_level_color(level: int) -> str:
        if level >= logging.CRITICAL:
            return BOLD_RED
        if level >= logging.ERROR:
            return RED
        if level >= logging.WARNING:
            return YELLOW
        if level >= logging.INFO:
            return RESET
        return BLUE


class UvicornAccessFilter(logging.Filter):
    QUIET_PATH = re.compile(
        r"/api/(?:health/ready|system-notes|projects(?:/[^/]+"
        r"(?:/firmware/runs/[^/]+(?:/(?:trace|marks|serial))?|/lab/results/[^/]+/(?:fields|impedance)|/lab/runs(?:/[^/]+)?)?)?)"
    )

    def __init__(self, debug: bool):
        super().__init__()
        self.debug = debug

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, (tuple, list)) or len(args) != 5:
            return True
        _, method, path, _, status = args
        if not isinstance(path, str) or not isinstance(status, int):
            return True
        if path.partition("?")[0].rstrip("/") == "/api/auth/github/callback":
            record.args = (*args[:2], path.partition("?")[0], *args[3:])
        if method == "GET" and status < 400 and self.QUIET_PATH.fullmatch(path.split("?", 1)[0]):
            if not self.debug:
                return False
            record.levelno = logging.DEBUG
            record.levelname = "DEBUG"
        return True


def configure_logging(stream: TextIO | None = None) -> None:
    levels = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }
    level = levels.get(os.getenv("LOG_LEVEL", "").strip().upper(), logging.INFO)
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setLevel(level)
    handler.setFormatter(ColoredFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
        logger.setLevel(logging.NOTSET)
    access = logging.getLogger("uvicorn.access")
    access.filters = [item for item in access.filters if not isinstance(item, UvicornAccessFilter)]
    access.addFilter(UvicornAccessFilter(level == logging.DEBUG))
    for name in ("httpx", "httpcore", "urllib3", "sse_starlette", "python_multipart"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger("mcp").setLevel(logging.INFO)


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = request_id.set(uuid4().hex)
        await self.app(scope, receive, send)
        # Not reset on an exception: uvicorn logs the traceback later in the same per-request task.
        request_id.reset(token)
