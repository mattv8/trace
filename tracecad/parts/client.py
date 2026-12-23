"""Bounded, credential-safe requests to a single supplier."""

import json
import logging
import threading
import time
from collections import deque
from urllib.parse import urlsplit

import httpx

from tracecad.parts.models import SourceError

_DAY = 86400
_MINUTE = 60
_CONNECT_TIMEOUT = 2
_WRITE_TIMEOUT = 1
_POOL_TIMEOUT = 1
_READ_TIMEOUT = 2
_BODY_DEADLINE = 6
_HTTP_TIMEOUT = httpx.Timeout(connect=_CONNECT_TIMEOUT, write=_WRITE_TIMEOUT,
                              pool=_POOL_TIMEOUT, read=_READ_TIMEOUT)
_BODY_LIMIT = 1024 * 1024


class RateLimiter:
    """Thread-safe rolling per-key minute and day limits."""

    def __init__(self, per_minute: int, per_day: int, clock=time.monotonic):
        self.per_minute = per_minute
        self.per_day = per_day
        self.clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def acquire(self, key: str = "") -> bool:
        with self._lock:
            now = self.clock()
            for old_key, events in list(self._events.items()):
                while events and events[0] <= now - _DAY:
                    events.popleft()
                if not events:
                    del self._events[old_key]
            events = self._events.get(key)
            if events and (len(events) >= self.per_day
                           or sum(event > now - _MINUTE for event in events) >= self.per_minute):
                return False
            if self.per_minute <= 0 or self.per_day <= 0:
                return False
            self._events.setdefault(key, deque()).append(now)
            return True


class SupplierClient:
    """Request JSON objects from one fixed HTTPS supplier."""

    def __init__(self, host: str, label: str, limiter: RateLimiter, transport=None, clock=time.monotonic):
        self.host = host
        self.label = label
        self.limiter = limiter
        self.transport = transport
        self.clock = clock
        self._pause_until = 0.0
        self._pause_status = "rate_limited"
        self._lock = threading.Lock()
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)

    def _error(self, status: str, refused: bool = False) -> SourceError:
        if refused:
            message = f"{self.label} refused the request; check the key and its permissions"
        elif status == "rejected":
            message = f"{self.label} rejected the configured key"
        elif status == "rate_limited":
            message = f"{self.label} request limit reached; try again later"
        else:
            message = f"{self.label} is unavailable"
        return SourceError(status, message)

    def _pause(self, retry_after: str | None, error: SourceError) -> None:
        try:
            seconds = int(retry_after) if retry_after is not None else 600
        except ValueError:
            seconds = 600
        with self._lock:
            until = self.clock() + max(1, min(_DAY, seconds))
            if until >= self._pause_until:
                self._pause_until = until
                self._pause_status = error.status

    def _url(self, path: str) -> str:
        parsed = urlsplit(f"https://{self.host}")
        if (parsed.hostname is None or parsed.netloc != self.host or parsed.username is not None
                or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
                or not path.startswith("/") or path.startswith("//") or "\\" in path):
            raise ValueError("Invalid supplier URL")
        return f"https://{self.host}{path}"

    def _status_error(self, response: httpx.Response) -> SourceError | None:
        if response.status_code == 200:
            return None
        status = {401: "rejected", 429: "rate_limited"}.get(response.status_code, "unavailable")
        error = self._error(status, response.status_code == 403)
        if response.status_code in (403, 429):
            self._pause(response.headers.get("retry-after"), error)
        return error

    def _read_body(self, response: httpx.Response, deadline: float) -> dict:
        if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
            raise ValueError("Encoded response")
        body = bytearray()
        chunks = iter([response.content] if response.is_stream_consumed else response.iter_raw())
        while True:
            if self.clock() >= deadline:
                raise ValueError("Response exceeded deadline")
            try:
                chunk = next(chunks)
            except StopIteration:
                break
            if self.clock() >= deadline or len(body) + len(chunk) > _BODY_LIMIT:
                raise ValueError("Response exceeded limit")
            body.extend(chunk)
        result = json.loads(body)
        if not isinstance(result, dict):
            raise TypeError("Response is not an object")
        return result

    def request(self, method: str, path: str, **options) -> dict:
        with self._lock:
            if self.clock() < self._pause_until:
                raise self._error(self._pause_status, self._pause_status == "unavailable")
            if not self.limiter.acquire():
                raise self._error("rate_limited")

        error = None
        result = None
        try:
            url = self._url(path)
            headers = httpx.Headers(options.pop("headers", None))
            headers["Accept-Encoding"] = "identity"
            headers["User-Agent"] = "Trace"
            deadline = self.clock() + _BODY_DEADLINE
            with (
                httpx.Client(transport=self.transport, follow_redirects=False, trust_env=False,
                             timeout=_HTTP_TIMEOUT) as client,
                client.stream(method, url, headers=headers, **options) as response,
            ):
                error = self._status_error(response)
                if error is None:
                    result = self._read_body(response, deadline)
        except Exception:  # noqa: BLE001 - supplier and transport failures must not expose request details
            error = self._error("unavailable")
        if error is not None:
            raise error
        return result
