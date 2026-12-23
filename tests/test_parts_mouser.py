import json
import logging
from dataclasses import asdict

import httpx
import pytest

from tracecad.parts.models import SourceError
from tracecad.parts.mouser import Mouser

KEY = "synthetic-mouser-secret"


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("TRACE_MOUSER_API_KEY", f" {KEY} ")


def source(payload, status=200):
    return Mouser(transport=httpx.MockTransport(lambda request: httpx.Response(status, json=payload)))


def response(parts):
    return {"Errors": [], "SearchResults": {"Parts": parts}}


def entry(number, **fields):
    return {"ManufacturerPartNumber": number, **fields}


def test_configured_reads_environment(monkeypatch):
    mouser = source(response([]))
    assert mouser.configured()
    monkeypatch.setenv("TRACE_MOUSER_API_KEY", "  ")
    assert not mouser.configured()
    monkeypatch.delenv("TRACE_MOUSER_API_KEY")
    assert not mouser.configured()


def test_request_mapping_and_no_cache():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=response([entry(
            " ABC123 ", Manufacturer=" Maker ", Category="Microcontrollers",
            Description="  one\n two  ", DataSheetUrl="//example.com/data.pdf",
            ProductDetailUrl="https://example.com/part",
            ProductAttributes=[{"AttributeName": "Packaging", "AttributeValue": "Reel"},
                               {"AttributeName": "Package / Case", "AttributeValue": " QFN-32 "}],
        )]))

    mouser = Mouser(transport=httpx.MockTransport(handler))
    result = mouser.search("ABC123", 2)[0]
    mouser.search("ABC123", 2)
    assert len(requests) == 2
    request = requests[0]
    assert request.method == "POST"
    assert request.url.host == "api.mouser.com"
    assert request.url.path == "/api/v1/search/keyword"
    assert dict(request.url.params) == {"apiKey": KEY}
    assert json.loads(request.content) == {"SearchByKeywordRequest": {
        "keyword": "ABC123", "records": 10, "startingRecord": 0, "searchOptions": "None",
    }}
    assert (result.source, result.name, result.mpn, result.match) == ("mouser", "ABC123", "ABC123", "exact")
    assert (result.manufacturer, result.category, result.description) == ("Maker", "Microcontrollers", "one two")
    assert (result.datasheet, result.source_url, result.package) == (
        "https://example.com/data.pdf", "https://example.com/part", "QFN-32")
    assert result.version is None and result.footprint is None
    assert result.processor.indication == "likely"
    assert result.as_of.endswith("Z") and len(result.as_of) == 20


def test_malformed_entries_and_packaging():
    parts = [None, 5, {}, entry(None), entry(["bad"]), entry("one", Manufacturer=42,
             Description={}, DataSheetUrl="javascript:bad", ProductAttributes=[None, {"AttributeName": "Packaging",
                                                                                   "AttributeValue": "Reel"}]),
             entry("two", ProductAttributes=[{"AttributeName": "Package/Case", "AttributeValue": "SOIC"}])]
    result = source(response(parts)).search("one", 10)
    assert [p.name for p in result] == ["one", "two"]
    assert result[0].manufacturer is None and result[0].datasheet is None and result[0].package is None
    assert result[1].package == "SOIC"


@pytest.mark.parametrize("parts", [None, {}, "invalid"])
def test_malformed_parts_are_unavailable(parts):
    with pytest.raises(SourceError, match="unavailable"):
        source(response(parts)).search("abc", 5)


def test_empty_results():
    assert source(response([])).search("abc", 5) == []
    assert source({"SearchResults": {"NumberOfResult": 0}}).search("abc", 5) == []


def test_encoded_and_invisible_secrets_are_removed():
    encoded = "".join(f"%{ord(c):02X}" for c in KEY)
    hidden = KEY[:5] + "\u200b" + KEY[5:]
    result = source(response([entry("ABC", Description=hidden,
                                    ProductDetailUrl=f"https://example.com/{encoded}")])).search("ABC", 5)[0]
    assert result.description is None and result.source_url is None


def test_ranking_deduplication_and_limit():
    parts = [entry("other"), entry("ABCDEF-Z"), entry("ABCDE"), entry("ABCDEF"),
             entry("abcdef", Manufacturer="Maker"), entry("ABCDEF", Manufacturer="maker"),
             entry("ABCDEF-Q")]
    result = source(response(parts)).search("ABCDEF", 4)
    assert [(p.name, p.match) for p in result] == [
        ("ABCDEF", "exact"), ("abcdef", "exact"), ("ABCDE", "base"), ("ABCDEF-Z", "prefix")]


@pytest.mark.parametrize(("errors", "status"), [
    ([{"Code": "InvalidApiKey", "Message": KEY}], "rejected"),
    ([{"PropertyName": "API Key"}], "rejected"),
    ([{"ResourceKey": "Api_Key_Invalid"}], "rejected"),
    ([{"Message": "The API key was refused"}], "rejected"),
    ([{"Message": KEY}], "unavailable"),
    ([None], "unavailable"),
])
def test_errors_are_fixed_and_safe(errors, status):
    with pytest.raises(SourceError) as caught:
        source({"Errors": errors}).search("ABC", 5)
    assert caught.value.status == status
    assert KEY not in repr(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_missing_search_results_is_unavailable():
    with pytest.raises(SourceError, match="Mouser is unavailable") as caught:
        source({"Errors": []}).search("ABC", 5)
    assert caught.value.status == "unavailable"


@pytest.mark.parametrize(("http_status", "status"), [(401, "rejected"), (429, "rate_limited"), (500, "unavailable")])
def test_http_errors_pass_through(http_status, status):
    with pytest.raises(SourceError) as caught:
        source({}, http_status).search("ABC", 5)
    assert caught.value.status == status
    assert KEY not in repr(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_key_never_in_results_exceptions_or_debug_logs(caplog):
    caplog.set_level(logging.DEBUG)
    payload = response([entry("ABC", Manufacturer=KEY, Category=KEY, Description=KEY,
                              DataSheetUrl=f"https://example.com/{KEY}",
                              ProductAttributes=[{"AttributeName": "Package/Case", "AttributeValue": KEY}])])
    assert KEY not in repr(asdict(source(payload).search("ABC", 5)[0]))

    def fail(request):
        raise httpx.ConnectError(f"request {request.url}")

    with pytest.raises(SourceError) as caught:
        Mouser(transport=httpx.MockTransport(fail)).search("ABC", 5)
    assert KEY not in repr(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert KEY not in caplog.text
