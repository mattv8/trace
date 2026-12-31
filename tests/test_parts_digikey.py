import json
import logging
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

from tracecad.parts.digikey import DigiKey
from tracecad.parts.models import SourceError


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("TRACE_DIGIKEY_CLIENT_ID", "client-synthetic")
    monkeypatch.setenv("TRACE_DIGIKEY_CLIENT_SECRET", "secret-synthetic")
    monkeypatch.delenv("TRACE_DIGIKEY_ACCOUNT_ID", raising=False)


def source(handler):
    return DigiKey(transport=httpx.MockTransport(handler))


def test_configured(monkeypatch):
    supplier = source(lambda request: httpx.Response(500))
    for client, secret, expected in [("", "", False), ("id", "", False), (" ", "key", False), (" id ", " key ", True)]:
        monkeypatch.setenv("TRACE_DIGIKEY_CLIENT_ID", client)
        monkeypatch.setenv("TRACE_DIGIKEY_CLIENT_SECRET", secret)
        assert supplier.configured() is expected


def test_request_and_mapping(credentials, monkeypatch):
    monkeypatch.setenv("TRACE_DIGIKEY_ACCOUNT_ID", "account-synthetic")
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "token-synthetic", "expires_in": 600})
        return httpx.Response(200, json={"ExactMatches": [{
            "ManufacturerProductNumber": "ABC123", "Manufacturer": {"Name": " Maker\nInc "},
            "Description": {"DetailedDescription": " detail\ntext ", "ProductDescription": "fallback"},
            "DatasheetUrl": "//example.org/sheet", "ProductUrl": "https://example.org/product",
            "Category": {"Name": "Components", "ChildCategories": [{"Name": "MCUs"}]},
            "Parameters": [{"ParameterText": "Supplier Device Package", "ValueText": "QFN"},
                           {"ParameterText": "Core Processor", "ValueText": "ARM\ncore"}],
        }]})

    supplier = source(handler)
    match = supplier.search("ABC123", 1)[0]
    assert parse_qs(requests[0].content.decode()) == {
        "client_id": ["client-synthetic"], "client_secret": ["secret-synthetic"], "grant_type": ["client_credentials"],
    }
    request = requests[1]
    assert request.url.path == "/products/v4/search/keyword"
    assert json.loads(request.content) == {"Keywords": "ABC123", "Limit": 10, "Offset": 0}
    assert request.headers["Authorization"] == "Bearer token-synthetic"
    for key, value in {"Client-Id": "client-synthetic", "Account-Id": "account-synthetic",
                       "Locale-Site": "US", "Locale-Language": "en", "Locale-Currency": "USD"}.items():
        assert request.headers[f"X-DIGIKEY-{key}"] == value
    assert (match.name, match.manufacturer, match.description, match.package) == ("ABC123", "Maker Inc", "detail text", "QFN")
    assert match.category == "Components > MCUs"
    assert match.processor.because == "DigiKey lists a core processor: ARM core"
    assert match.datasheet == "https://example.org/sheet"
    assert match.as_of.endswith("Z") and match.footprint is None and match.version is None


def test_token_reuse_expiry_and_credentials(credentials, monkeypatch):
    now = [100.0]
    monkeypatch.setattr("tracecad.parts.digikey.time", SimpleNamespace(monotonic=lambda: now[0]))
    tokens = []

    def handler(request):
        if request.url.path.endswith("token"):
            tokens.append(request.content)
            return httpx.Response(200, json={"access_token": f"token-{len(tokens)}", "expires_in": 100})
        return httpx.Response(200, json={"ProductsCount": 0})

    supplier = source(handler)
    supplier.search("ABC", 1)
    supplier.search("ABC", 1)
    assert len(tokens) == 1
    now[0] += 91
    supplier.search("ABC", 1)
    monkeypatch.setenv("TRACE_DIGIKEY_CLIENT_SECRET", "different-synthetic")
    supplier.search("ABC", 1)
    assert len(tokens) == 3


def test_parallel_fetches_one_token(credentials):
    tokens = []

    def handler(request):
        if request.url.path.endswith("token"):
            tokens.append(1)
            return httpx.Response(200, json={"access_token": "token-synthetic", "expires_in": 600})
        return httpx.Response(200, json={"ProductsCount": 0})

    supplier = source(handler)
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda _: supplier.search("ABC", 1), range(8)))
    assert len(tokens) == 1


def test_refresh_only_once_for_reused_token(credentials):
    calls = []
    reject = [False]

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": f"token-{calls.count('/v1/oauth2/token')}", "expires_in": 600})
        return httpx.Response(401 if reject[0] else 200, json={"ProductsCount": 0})

    supplier = source(handler)
    supplier.search("ABC", 1)
    reject[0] = True
    with pytest.raises(SourceError) as error:
        supplier.search("ABC", 1)
    assert error.value.status == "rejected"
    assert calls.count("/v1/oauth2/token") == 2
    assert calls.count("/products/v4/search/keyword") == 3


@pytest.mark.parametrize("response", [
    {}, {"access_token": "", "expires_in": 1}, {"access_token": "token", "expires_in": None},
    {"access_token": "token", "expires_in": True}, {"access_token": "token", "expires_in": -1},
])
def test_bad_token_response(credentials, response):
    supplier = source(lambda request: httpx.Response(200, json=response))
    with pytest.raises(SourceError) as error:
        supplier.search("ABC", 1)
    assert error.value.status == "unavailable"


@pytest.mark.parametrize("variable", ["TRACE_DIGIKEY_CLIENT_ID", "TRACE_DIGIKEY_CLIENT_SECRET", "TRACE_DIGIKEY_ACCOUNT_ID"])
def test_invalid_header_fails_before_request(credentials, monkeypatch, variable):
    monkeypatch.setenv(variable, "unsafe\nvalue")
    calls = []
    supplier = source(lambda request: calls.append(request))
    with pytest.raises(SourceError) as error:
        supplier.search("ABC", 1)
    assert error.value.status == "rejected"
    assert not calls


def test_ranking_dedupe_malformed_and_fallbacks(credentials):
    def product(number, manufacturer="Maker", **extra):
        return {"ManufacturerProductNumber": number, "Manufacturer": {"Name": manufacturer}, **extra}

    payload = {"ExactMatches": [None, product("unrelated"), product("ABC123X")], "Products": [
        product("abc123x"), product("ABC123"), product("ABC12"), product("ABC12345", "Other"),
        product("ABC123", "Other", Description={"DetailedDescription": None, "ProductDescription": "fallback"},
                Parameters=[None, {"ParameterText": "Supplier Device Package", "ValueText": "-"},
                            {"ParameterText": "Package / Case", "ValueText": "SOP"}],
                Category={"Name": "MCUs", "ChildCategories": [{}, {}]}),
        {"ManufacturerProductNumber": {}},
    ]}

    def handler(request):
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "token-synthetic", "expires_in": 600})
        return httpx.Response(200, json=payload)

    matches = source(handler).search("ABC123", 5)
    assert [(part.name, part.match) for part in matches] == [
        ("ABC123", "exact"), ("ABC123", "exact"), ("ABC12", "base"),
        ("ABC123X", "prefix"), ("ABC12345", "prefix"),
    ]
    assert matches[1].package == "SOP" and matches[1].description == "fallback"
    assert matches[1].processor.indication == "likely"


@pytest.mark.parametrize(("status", "expected"), [(401, "rejected"), (429, "rate_limited"), (500, "unavailable")])
def test_search_error_status(credentials, status, expected):
    def handler(request):
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "token-synthetic", "expires_in": 600})
        return httpx.Response(status)

    with pytest.raises(SourceError) as error:
        source(handler).search("ABC", 1)
    assert error.value.status == expected


def test_secrets_never_returned_or_logged(credentials, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(request):
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "token-synthetic", "expires_in": 600})
        return httpx.Response(200, json={"Products": [{"ManufacturerProductNumber": "secret-synthetic",
                                                       "Description": {"ProductDescription": "token-synthetic"}}]})

    supplier = source(handler)
    output = repr(supplier.search("ABC", 1)) + repr(supplier) + caplog.text
    assert all(secret not in output for secret in ("secret-synthetic", "client-synthetic", "token-synthetic"))


@pytest.mark.parametrize(("payload", "valid"), [
    ({}, False), ({"Products": "bad", "ProductsCount": 0}, False),
    ({"Products": None, "ProductsCount": 0}, True), ({"Products": []}, True),
])
def test_search_response_shape(credentials, payload, valid):
    def handler(request):
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "token-synthetic", "expires_in": 600})
        return httpx.Response(200, json=payload)

    if valid:
        assert source(handler).search("ABC", 1) == []
    else:
        with pytest.raises(SourceError, match="unavailable"):
            source(handler).search("ABC", 1)


def test_account_number_is_not_redacted(credentials, monkeypatch):
    monkeypatch.setenv("TRACE_DIGIKEY_ACCOUNT_ID", "123")

    def handler(request):
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "token-synthetic", "expires_in": 600})
        return httpx.Response(200, json={"Products": [{"ManufacturerProductNumber": "ABC123",
            "DatasheetUrl": "https://example.com/ABC123", "ProductUrl": "https://example.com/123"}]})

    match = source(handler).search("ABC123", 1)[0]
    assert (match.name, match.datasheet, match.source_url) == (
        "ABC123", "https://example.com/ABC123", "https://example.com/123")


def test_transport_exception_does_not_leak(credentials, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(request):
        raise RuntimeError("secret-synthetic client-synthetic")

    with pytest.raises(SourceError) as error:
        source(handler).search("ABC", 1)
    assert error.value.__cause__ is None and error.value.__context__ is None
    assert "secret-synthetic" not in str(error.value) + caplog.text
    assert "client-synthetic" not in str(error.value) + caplog.text


def test_fresh_token_rejection_is_not_retried(credentials):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "token-synthetic", "expires_in": 600})
        return httpx.Response(401)

    with pytest.raises(SourceError):
        source(handler).search("ABC", 1)
    assert len(calls) == 2
