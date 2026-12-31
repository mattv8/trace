"""Contract tests for server-rendered OAuth pages."""

import html
import re
from html.parser import HTMLParser
from pathlib import Path

from tracecad.identity.oauth_pages import PAGE_TOKENS, consent_page, error_page

ROOT = Path(__file__).resolve().parents[1]


class Elements(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.elements = []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


def test_page_tokens_match_web_tokens():
    css = (ROOT / "apps/web/src/styles/tokens.css").read_text()
    root = re.search(r":root\s*\{([^}]*)\}", css)
    assert root
    declarations = re.sub(r"/\*.*?\*/", "", root.group(1), flags=re.DOTALL)
    tokens = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+)\s*;", declarations))
    assert PAGE_TOKENS
    assert {name: tokens[name].strip() for name in PAGE_TOKENS} == PAGE_TOKENS


def test_consent_escapes_interpolated_values_and_marks_loopback():
    client = "<img src=x onerror=1>"
    signed_in = "<b>x</b>@e.com"
    page = consent_page(client, 'localhost:1234"><x', True, signed_in, 'token"><x')
    assert page.count(html.escape(client, quote=True)) == 2
    assert html.escape(signed_in, quote=True) in page
    assert html.escape('localhost:1234"><x', quote=True) in page
    assert html.escape('token"><x', quote=True) in page
    assert client not in page
    assert signed_in not in page
    assert " on this computer" in page
    assert "<script" not in page.lower()


def test_consent_omits_signed_in_and_loopback_text():
    page = consent_page("Example", "client.example", False, None, "token")
    assert "Read and change every project you can open, and your system notes, as you" in page
    assert 'id="oauth-signed-in"' not in page
    assert " on this computer" not in page


def test_error_alert_and_optional_escaped_detail():
    message = '<img src=x onerror="1">'
    detail = '<b>detail</b> "quoted"'
    page = error_page(message, detail)
    elements = Elements(page).elements
    assert any(attrs.get("id") == "oauth-error-message" and attrs.get("role") == "alert"
               for _, attrs in elements)
    assert html.escape(message, quote=True) in page
    assert any(attrs.get("id") == "oauth-error-detail" for _, attrs in elements)
    assert html.escape(detail, quote=True) in page
    assert 'id="oauth-error-detail"' not in error_page(message)
    assert "<script" not in page.lower()


def test_page_styles_keep_hex_colours_in_root_and_have_no_error_stripe():
    for page in (consent_page("Example", "client.example", False, None, "token"), error_page("Error")):
        root = re.search(r":root\s*\{[^}]*\}", page)
        assert root
        without_root = page[:root.start()] + page[root.end():]
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", without_root)
        assert "border-inline-start" not in page


def _oauth_pages() -> list[str]:
    return [consent_page("Example", "client.example", False, None, "token"), error_page("Error")]


def test_brand_mark_is_inline_currentcolor_svg_on_both_pages():
    for page in _oauth_pages():
        elements = Elements(page).elements
        brands = [attrs for tag, attrs in elements if tag == "p" and "account-brand" in attrs.get("class", "").split()]
        assert len(brands) == 1
        svg = next(attrs for tag, attrs in elements if tag == "svg" and "logo-mark" in attrs.get("class", "").split())
        assert {key: svg[key] for key in ("width", "height", "viewbox", "fill", "aria-hidden")} == {
            "width": "24", "height": "24", "viewbox": "0 0 24 24", "fill": "currentColor", "aria-hidden": "true"}
        assert any(tag == "circle" and all(attrs.get(k) == v for k, v in
                   {"cx": "11.6", "cy": "13", "r": "5.4", "fill": "black"}.items()) for tag, attrs in elements)
        assert not any(tag in {"img", "link", "script"} for tag, _ in elements)


def test_brand_mark_masks_resolve_inside_the_document():
    for page in _oauth_pages():
        for mask_id in (attrs["id"] for tag, attrs in Elements(page).elements if tag == "mask"):
            assert f"url(#{mask_id})" in page


def test_brand_css_mirrors_account_gate():
    css = (ROOT / "apps/web/src/accounts/AccountGate.css").read_text()
    rule = re.search(r"^\.account-brand\s*\{([^}]*)\}", css, re.MULTILINE)
    assert rule
    declarations = dict(part.strip().split(":", 1) for part in rule[1].split(";") if part.strip())
    for page in _oauth_pages():
        rendered = re.search(r"\.account-brand\s*\{([^}]*)\}", page)
        assert rendered
        assert dict(part.strip().split(":", 1) for part in rendered[1].split(";") if part.strip()) == declarations
