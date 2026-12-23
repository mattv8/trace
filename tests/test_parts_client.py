import concurrent.futures
import logging

import httpx
import pytest

from tracecad.parts.client import RateLimiter, SupplierClient
from tracecad.parts.models import SourceError


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now


def client(handler, clock=None, limiter=None):
    clock = clock or Clock()
    return SupplierClient("supplier.example", "Supplier", limiter or RateLimiter(100, 100, clock),
                          httpx.MockTransport(handler), clock)


def test_limiter_windows_keys_cleanup_and_refusals():
    clock = Clock()
    limiter = RateLimiter(1, 2, clock)
    assert limiter.acquire("a")
    assert not limiter.acquire("a")
    assert limiter.acquire("b")
    clock.now = 60
    assert limiter.acquire("a")
    clock.now = 120
    assert not limiter.acquire("a")
    clock.now = 86400
    assert limiter.acquire("a")
    assert "b" not in limiter._events


def test_limiter_concurrent():
    limiter = RateLimiter(10, 10)
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        assert sum(executor.map(lambda _: limiter.acquire("a"), range(100))) == 10


@pytest.mark.parametrize(("status", "expected"), [
    (301, "unavailable"), (400, "unavailable"), (401, "rejected"),
    (403, "unavailable"), (404, "unavailable"), (429, "rate_limited"),
    (500, "unavailable"),
])
def test_status_mapping(status, expected):
    instance = client(lambda request: httpx.Response(status, headers={"location": "https://evil.example"}))
    with pytest.raises(SourceError) as error:
        instance.request("GET", "/part")
    assert error.value.status == expected
    if status == 403:
        assert "refused" in str(error.value)


@pytest.mark.parametrize(("status", "message"), [
    (401, "Supplier rejected the configured key"),
    (403, "Supplier refused the request; check the key and its permissions"),
    (429, "Supplier request limit reached; try again later"),
    (500, "Supplier is unavailable"),
])
def test_actionable_fixed_messages(status, message):
    with pytest.raises(SourceError) as error:
        client(lambda request: httpx.Response(status)).request("GET", "/")
    assert str(error.value) == message


@pytest.mark.parametrize(("status", "expected"), [(403, "unavailable"), (429, "rate_limited")])
def test_pause_preserves_reason(status, expected):
    instance = client(lambda request: httpx.Response(status))
    with pytest.raises(SourceError) as first:
        instance.request("GET", "/")
    with pytest.raises(SourceError) as second:
        instance.request("GET", "/")
    assert second.value.status == expected
    assert str(second.value) == str(first.value)


def test_phase_timeouts_fit_wall_budget():
    def handler(request):
        timeout = request.extensions["timeout"]
        assert all(timeout[phase] > 0 for phase in ("connect", "write", "pool", "read"))
        assert sum(timeout.values()) <= 8
        assert timeout["read"] >= 4, "suppliers were seen to take 1.8 seconds, so 2 is too short"
        return httpx.Response(200, json={})
    assert client(handler).request("GET", "/") == {}


@pytest.mark.parametrize("body", [b"[]", b"invalid"])
def test_invalid_json(body):
    with pytest.raises(SourceError) as error:
        client(lambda request: httpx.Response(200, content=body)).request("GET", "/")
    assert error.value.status == "unavailable"


def test_json_recursion_error(monkeypatch):
    def fail(_body):
        raise RecursionError("too deep")
    monkeypatch.setattr("tracecad.parts.client.json.loads", fail)
    with pytest.raises(SourceError) as error:
        client(lambda request: httpx.Response(200, content=b"{}")).request("GET", "/")
    assert error.value.status == "unavailable"


@pytest.mark.parametrize("size", [1048576, 1048577])
def test_size_limit(size):
    body = b'{"x":"' + b"a" * (size - 8) + b'"}'
    instance = client(lambda request: httpx.Response(200, content=body))
    if size == 1048576:
        assert len(instance.request("GET", "/")["x"]) == size - 8
    else:
        with pytest.raises(SourceError):
            instance.request("GET", "/")


def test_encoded_response_rejected():
    instance = client(lambda request: httpx.Response(200, headers={"content-encoding": "gzip"}, content=b"{}"))
    with pytest.raises(SourceError):
        instance.request("GET", "/")


@pytest.mark.parametrize("path", ["//evil.example/", "https://evil.example/", "/\\evil.example", "relative"])
def test_rejects_host_changing_paths(path):
    instance = client(lambda request: pytest.fail("must not send"))
    with pytest.raises(SourceError):
        instance.request("GET", path)


def test_pause_and_recovery_without_spending_limit():
    clock = Clock()
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"retry-after": "2"}) if len(calls) == 1 else httpx.Response(200, json={})
    instance = client(handler, clock, RateLimiter(2, 2, clock))
    for _ in range(2):
        with pytest.raises(SourceError) as error:
            instance.request("GET", "/")
        assert error.value.status == "rate_limited"
    clock.now = 2
    assert instance.request("GET", "/") == {}
    assert len(calls) == 2


def test_no_secret_in_logs_or_exception(caplog):
    secret = "synthetic-secret-value"
    caplog.set_level(logging.DEBUG)
    def handler(request):
        raise httpx.ConnectError(str(request.url), request=request)
    instance = client(handler)
    with pytest.raises(SourceError) as error:
        instance.request("POST", "/", params={"key": secret}, headers={"key": secret}, json={"key": secret})
    assert secret not in caplog.text
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert secret not in str(error.value)


def test_success_does_not_log_secrets(caplog):
    secret = "synthetic-success-secret"
    caplog.set_level(logging.DEBUG)
    instance = client(lambda request: httpx.Response(200, json={}))
    assert instance.request("POST", "/", params={"key": secret}, headers={"key": secret}, json={"key": secret}) == {}
    assert secret not in caplog.text


@pytest.mark.parametrize(("header", "delay"), [(None, 600), ("invalid", 600), ("0", 1), ("999999", 86400)])
def test_retry_after_boundaries(header, delay):
    clock = Clock()
    headers = {"retry-after": header} if header is not None else {}
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(403, headers=headers) if len(calls) == 1 else httpx.Response(200, json={})
    instance = client(handler, clock)
    with pytest.raises(SourceError):
        instance.request("GET", "/")
    clock.now = delay - 0.5
    with pytest.raises(SourceError) as error:
        instance.request("GET", "/")
    assert error.value.status == "unavailable"
    clock.now = delay
    assert instance.request("GET", "/") == {}


def test_request_configuration_and_no_cookies(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://invalid.example:1234")
    def handler(request):
        assert request.url.host == "supplier.example"
        assert request.headers["accept-encoding"] == "identity"
        assert "Trace" in request.headers["user-agent"]
        assert "cookie" not in request.headers
        return httpx.Response(200, headers={"set-cookie": "secret=value"}, json={})
    instance = client(handler)
    assert instance.request("GET", "/") == {}
    assert instance.request("GET", "/") == {}


def test_drip_deadline():
    clock = Clock()
    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"x":'
            clock.now = 9
            yield b"1}"
    instance = client(lambda request: httpx.Response(200, stream=Drip()), clock)
    with pytest.raises(SourceError):
        instance.request("GET", "/")


def test_body_read_does_not_start_at_deadline():
    clock = Clock()
    class Body(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("read must not start after the body deadline")
            yield b"{}"
    def handler(request):
        clock.now = 6
        return httpx.Response(200, stream=Body())
    with pytest.raises(SourceError):
        client(handler, clock).request("GET", "/")
