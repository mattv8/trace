import httpx
import pytest


@pytest.mark.parametrize("verified", [False, True, None])
def test_only_verified_primary_email_can_open_a_request(tmp_path, monkeypatch, verified):
    from tracecad.identity import github

    secret = tmp_path / "client"
    secret.write_text("test-secret\n")
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://trace.example.org")
    monkeypatch.setenv("TRACE_GITHUB_CLIENT_ID", "test-client")
    monkeypatch.setenv("TRACE_GITHUB_CLIENT_SECRET_FILE", str(secret))

    def respond(request):
        if request.url.host == "github.com":
            assert request.method == "POST"
            assert b"code_verifier=proof" in request.content
            assert b"client_secret=test-secret" in request.content
            return httpx.Response(200, json={"access_token": "test-token", "scope": "user:email"})
        assert request.url.host == "api.github.com"
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.url.path == "/user":
            return httpx.Response(200, json={"id": 72, "login": "octo", "email": "public@example.org"})
        assert request.url.path == "/user/emails"
        if verified is None:
            return httpx.Response(503)
        return httpx.Response(200, json=[
            {"email": "other@example.org", "verified": True, "primary": False},
            {"email": "primary@example.org", "verified": verified, "primary": True},
        ])

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    identity = github.exchange("code", "proof")
    assert identity == github.Identity("72", "octo", "primary@example.org" if verified else None)
