import base64
import smtplib
import socketserver
import ssl
import subprocess
import threading
import traceback
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from unittest.mock import MagicMock

import pytest
from jinja2 import DictLoader, UndefinedError

from tracecad import emails
from tracecad.identity import mail


@pytest.fixture(autouse=True)
def clear_smtp_env(monkeypatch):
    for name in (
        "HOST",
        "PORT",
        "SECURITY",
        "FROM",
        "USERNAME",
        "PASSWORD_FILE",
        "DOMAIN",
        "AUTHENTICATION",
    ):
        monkeypatch.delenv(f"TRACE_SMTP_{name}", raising=False)


def configure(monkeypatch, **values):
    monkeypatch.setenv("TRACE_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("TRACE_SMTP_FROM", "trace@example.com")
    for name, value in values.items():
        monkeypatch.setenv(f"TRACE_SMTP_{name}", value)


def test_missing_host_disables_mail():
    assert mail.settings() is None


@pytest.mark.parametrize(("security", "port"), [("starttls", 587), ("tls", 465)])
def test_default_ports(monkeypatch, security, port):
    configure(monkeypatch, SECURITY=security)
    assert mail.settings().port == port


@pytest.mark.parametrize(("security", "port"), [("starttls", 587), ("tls", 465)])
def test_empty_port_uses_security_default(monkeypatch, security, port):
    configure(monkeypatch, SECURITY=security, PORT="")
    assert mail.settings().port == port


def test_explicit_port(monkeypatch):
    configure(monkeypatch, SECURITY="tls", PORT="2465")
    assert mail.settings().port == 2465


@pytest.mark.parametrize(
    "domain",
    [
        "bad\nname",
        "-bad.example",
        "bad-.example",
        "bad..example",
        "a" * 64 + ".example",
        "bad_name",
        ".",
        "mail.example.com..",
    ],
)
def test_invalid_smtp_domain_is_rejected(monkeypatch, domain):
    configure(monkeypatch, DOMAIN=domain)
    with pytest.raises(ValueError):
        mail.settings()


@pytest.mark.parametrize("security", ["starttls", "tls"])
@pytest.mark.parametrize("domain", ["mail.example.com", "mail.example.com."])
def test_smtp_domain_passed_to_connection(monkeypatch, security, domain):
    configure(monkeypatch, SECURITY=security, DOMAIN=domain)
    connection = MagicMock()
    factory = MagicMock(return_value=connection)
    monkeypatch.setattr(
        mail.smtplib, "SMTP" if security == "starttls" else "SMTP_SSL", factory
    )
    mail.send_reset(mail.settings(), "user@example.com", "https://example.com/reset", 1735689605)
    assert factory.call_args.kwargs["local_hostname"] == "mail.example.com"


@pytest.mark.parametrize("mode", ["login", "PLAIN", "invalid"])
def test_invalid_authentication_mode_rejected(monkeypatch, mode):
    configure(monkeypatch, AUTHENTICATION=mode)
    with pytest.raises(ValueError):
        mail.settings()


def test_plain_authentication_requires_credentials(monkeypatch):
    configure(monkeypatch, AUTHENTICATION="plain")
    with pytest.raises(ValueError):
        mail.settings()


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_plain_authentication_requires_tls_and_advertised_mechanism(
    monkeypatch, tmp_path, security
):
    password = tmp_path / "password"
    password.write_text("secret\n")
    configure(
        monkeypatch,
        SECURITY=security,
        USERNAME="user",
        PASSWORD_FILE=str(password),
        AUTHENTICATION="plain",
    )
    client = MagicMock()
    client.ehlo.return_value = (250, b"ok")
    client.esmtp_features = {"auth": "LOGIN PLAIN"}
    connection = MagicMock()
    connection.__enter__.return_value = client
    monkeypatch.setattr(
        mail.smtplib,
        "SMTP" if security == "starttls" else "SMTP_SSL",
        MagicMock(return_value=connection),
    )
    mail.send_reset(mail.settings(), "user@example.com", "https://example.com/reset", 1735689605)
    assert client.user == "user"
    assert client.password == "secret"
    client.auth.assert_called_once_with("PLAIN", client.auth_plain)
    client.login.assert_not_called()
    methods = [call[0] for call in client.method_calls]
    assert methods.index("ehlo") < methods.index("auth") < methods.index("send_message")
    if security == "starttls":
        assert methods.index("starttls") < methods.index("ehlo")


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_smtp_plain_authentication_over_loopback_tls(monkeypatch, tmp_path, security):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
         "-addext", "subjectAltName=IP:127.0.0.1"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    received = []

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(5.0)
            try:
                self.handle_client()
            finally:
                self.rfile.close()
                self.wfile.close()
                self.connection.close()

        def handle_client(self):
            secure = security == "tls"
            if secure:
                self.connection = context.wrap_socket(self.connection, server_side=True)
                self.rfile = self.connection.makefile("rb")
                self.wfile = self.connection.makefile("wb")
            self.wfile.write(b"220 localhost ESMTP\r\n")
            self.wfile.flush()
            while line := self.rfile.readline():
                command = line.rstrip(b"\r\n")
                if command.startswith(b"ehlo "):
                    response = (b"250-localhost\r\n250 AUTH PLAIN\r\n" if secure
                                else b"250-localhost\r\n250 STARTTLS\r\n")
                elif command == b"STARTTLS":
                    self.wfile.write(b"220 Ready\r\n")
                    self.wfile.flush()
                    self.connection = context.wrap_socket(self.connection, server_side=True)
                    self.rfile = self.connection.makefile("rb")
                    self.wfile = self.connection.makefile("wb")
                    secure = True
                    continue
                elif command.startswith(b"AUTH PLAIN "):
                    received.append(("auth", secure, base64.b64decode(command.split()[-1])))
                    response = b"235 authenticated\r\n"
                elif command.lower().startswith((b"mail from:", b"rcpt to:")):
                    response = b"250 OK\r\n"
                elif command.lower() == b"data":
                    self.wfile.write(b"354 send data\r\n")
                    self.wfile.flush()
                    message = bytearray()
                    while (part := self.rfile.readline()) != b".\r\n":
                        if not part:
                            return
                        message.extend(part)
                    received.append(("message", secure, bytes(message)))
                    response = b"250 queued\r\n"
                elif command == b"QUIT":
                    self.wfile.write(b"221 goodbye\r\n")
                    self.wfile.flush()
                    return
                else:
                    response = b"500 unknown command\r\n"
                self.wfile.write(response)
                self.wfile.flush()

    server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        password = tmp_path / "password"
        password.write_text("secret")
        configure(monkeypatch, HOST="127.0.0.1", PORT=str(server.server_address[1]),
                  SECURITY=security, USERNAME="user", PASSWORD_FILE=str(password), AUTHENTICATION="plain")
        monkeypatch.setenv("SSL_CERT_FILE", str(cert))
        mail.send_reset(mail.settings(), "user@example.com", "https://example.com/reset", 1735689605)
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()
    assert not thread.is_alive()
    assert received[0] == ("auth", True, b"\x00user\x00secret")
    assert received[1][0:2] == ("message", True)
    assert b"user@example.com" in received[1][2]


@pytest.mark.parametrize("ehlo_code,mechanisms", [(250, "LOGIN"), (500, "PLAIN")])
def test_plain_authentication_fails_closed(
    monkeypatch, tmp_path, ehlo_code, mechanisms
):
    password = tmp_path / "password"
    password.write_text("secret")
    configure(
        monkeypatch,
        USERNAME="user",
        PASSWORD_FILE=str(password),
        AUTHENTICATION="plain",
    )
    client = MagicMock()
    client.ehlo.return_value = (ehlo_code, b"response")
    client.esmtp_features = {"auth": mechanisms}
    connection = MagicMock()
    connection.__enter__.return_value = client
    monkeypatch.setattr(mail.smtplib, "SMTP", MagicMock(return_value=connection))
    with pytest.raises(smtplib.SMTPException):
        mail.send_reset(
            mail.settings(), "user@example.com", "https://example.com/reset", 1735689605
        )
    client.auth.assert_not_called()
    client.login.assert_not_called()
    client.send_message.assert_not_called()


def test_plain_authentication_does_not_expose_credentials_when_tls_fails(
    monkeypatch, tmp_path
):
    password = tmp_path / "password"
    password.write_text("secret")
    configure(
        monkeypatch,
        USERNAME="user",
        PASSWORD_FILE=str(password),
        AUTHENTICATION="plain",
    )
    client = MagicMock()
    client.starttls.side_effect = ssl.SSLError("TLS failed")
    connection = MagicMock()
    connection.__enter__.return_value = client
    monkeypatch.setattr(mail.smtplib, "SMTP", MagicMock(return_value=connection))
    with pytest.raises(ssl.SSLError):
        mail.send_reset(
            mail.settings(), "user@example.com", "https://example.com/reset", 1735689605
        )
    assert "user" not in vars(client)
    assert "password" not in vars(client)
    client.ehlo.assert_not_called()
    client.auth.assert_not_called()
    client.send_message.assert_not_called()


@pytest.mark.parametrize(
    "values",
    [
        {"SECURITY": "plain"},
        {"PORT": "0"},
        {"PORT": "65536"},
        {"PORT": "no"},
        {"FROM": "bad\nBcc: other@example.com"},
        {"FROM": "bad"},
        {"USERNAME": "user"},
        {"PASSWORD_FILE": "/secret"},
    ],
)
def test_invalid_configuration_is_rejected(monkeypatch, values):
    configure(monkeypatch, **values)
    with pytest.raises(ValueError):
        mail.settings()


def test_missing_sender_is_value_error(monkeypatch):
    monkeypatch.setenv("TRACE_SMTP_HOST", "smtp.example.com")
    with pytest.raises(ValueError, match="Invalid email address"):
        mail.settings()


@pytest.mark.parametrize(
    "kind", ["missing", "directory", "empty", "newline", "unreadable", "invalid_utf8"]
)
def test_unusable_password_file_is_rejected_without_details(
    monkeypatch, tmp_path, kind
):
    path = tmp_path / "secret-path"
    if kind == "directory":
        path.mkdir()
    elif kind == "invalid_utf8":
        path.write_bytes(b"\xff")
    elif kind != "missing":
        path.write_text(
            "\n" if kind == "newline" else ("" if kind == "empty" else "secret")
        )
    if kind == "unreadable":
        monkeypatch.setattr(
            type(path), "read_text", MagicMock(side_effect=PermissionError("secret"))
        )
    configure(monkeypatch, USERNAME="user", PASSWORD_FILE=str(path))
    with pytest.raises(ValueError) as error:
        mail.settings()
    assert "secret" not in "".join(traceback.format_exception(error.value))
    assert str(path) not in str(error.value)


def test_settings_repr_hides_credentials(monkeypatch, tmp_path):
    password = tmp_path / "secret-path"
    password.write_text("secret")
    configure(monkeypatch, USERNAME="private-user", PASSWORD_FILE=str(password))
    representation = repr(mail.settings())
    assert "private-user" not in representation
    assert str(password) not in representation
    assert "secret" not in representation


class LinkCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.extend(value for name, value in attrs if name == "href")


def test_render_message_supports_another_template(monkeypatch):
    loader = DictLoader(
        {
            "notice.txt": "{{ subject }}: {{ name }}",
            "notice.html": "<h1>{{ subject }}</h1><p>{{ name }}</p>",
        }
    )
    monkeypatch.setattr(
        emails, "_environment", emails._environment.overlay(loader=loader)
    )
    rendered = emails.render_message("notice", "Notice", name="<friend>")
    assert rendered.subject == "Notice"
    assert rendered.text == "Notice: <friend>"
    assert rendered.html == "<h1>Notice</h1><p>&lt;friend&gt;</p>"
    with pytest.raises(UndefinedError):
        emails.render_message("notice", "Notice")


def test_send_message_delivers_rendered_message(monkeypatch):
    configure(monkeypatch)
    client = MagicMock()
    connection = MagicMock()
    connection.__enter__.return_value = client
    monkeypatch.setattr(mail.smtplib, "SMTP", MagicMock(return_value=connection))
    rendered = emails.Message("Notice", "Text content", "<p>HTML content</p>")
    mail.send_message(mail.settings(), "user@example.com", rendered)
    message = BytesParser(policy=policy.default).parsebytes(
        client.send_message.call_args.args[0].as_bytes()
    )
    assert message["Subject"] == "Notice"
    parts = list(message.iter_parts())
    assert [part.get_content_type() for part in parts] == ["text/plain", "text/html"]
    assert parts[0].get_content().strip() == "Text content"
    assert parts[1].get_content().strip() == "<p>HTML content</p>"


def test_password_reset_renderer_escapes_html_and_preserves_text():
    url = 'https://example.com/reset?x=1&y="quoted"'
    result = emails.password_reset(url, 1735689605, 30)
    assert url in result.text
    assert "01 Jan 2025, 00:00:05 UTC" in result.text and "01 Jan 2025, 00:00:05 UTC" in result.html
    assert "&amp;" in result.html
    links = LinkCollector()
    links.feed(result.html)
    assert url in links.links
    assert url not in result.html


def test_password_reset_renders_exact_utc_deadline_before_link():
    result = emails.password_reset("https://example.com/reset", 1735689605, 30)
    for body in (result.text, result.html):
        assert body.index("01 Jan 2025, 00:00:05 UTC") < body.index("https://example.com/reset")
    assert result.text.count("01 Jan 2025, 00:00:05 UTC") == 1
    assert result.html.count("01 Jan 2025, 00:00:05 UTC") == 2


def test_html_macros_escape_and_missing_variables_fail(monkeypatch):
    loader = DictLoader(
        {
            "password_reset.html": (
                '{% from "components/test.html" import link %}{{ link(url) }}'
            ),
            "components/test.html": '{% macro link(value) %}<a href="{{ value }}">'
            "{{ value }}</a>{% endmacro %}",
            "password_reset.txt": "{{ url }} {{ missing }}",
        }
    )
    monkeypatch.setattr(
        emails, "_environment", emails._environment.overlay(loader=loader)
    )
    with pytest.raises(UndefinedError):
        emails.password_reset('https://example.com/?a=1&b="x"', 1735689605, 30)
    html = emails._environment.get_template("password_reset.html").render(
        url='https://example.com/?a=1&b="x"'
    )
    assert "&amp;" in html and "&#34;" in html


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_send_uses_verified_tls_and_delivers_message(monkeypatch, security):
    configure(monkeypatch, SECURITY=security)
    monkeypatch.setattr(mail, "RESET_LIFETIME", 17 * 60)
    client = MagicMock()
    connection = MagicMock()
    connection.__enter__.return_value = client
    factory = MagicMock(return_value=connection)
    monkeypatch.setattr(
        mail.smtplib, "SMTP" if security == "starttls" else "SMTP_SSL", factory
    )
    mail.send_reset(
        mail.settings(), "user@example.com", "https://example.com/#/reset/token", 1735689605
    )
    context = (
        client.starttls.call_args.kwargs["context"]
        if security == "starttls"
        else factory.call_args.kwargs["context"]
    )
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert factory.call_args.kwargs["timeout"] > 0
    message = BytesParser(policy=policy.default).parsebytes(
        client.send_message.call_args.args[0].as_bytes()
    )
    assert message["From"] == "trace@example.com"
    assert message["To"] == "user@example.com"
    assert message.get_content_type() == "multipart/alternative"
    parts = list(message.iter_parts())
    assert [part.get_content_type() for part in parts] == ["text/plain", "text/html"]
    assert "17 minutes" in parts[1].get_content()
    body = parts[0].get_content()
    assert "Trace" in body
    assert "01 Jan 2025, 00:00:05 UTC" in body
    assert "17 minutes" in body
    assert "once" in body
    assert "ignore" in body.lower()
    assert "https://example.com/#/reset/token" in body.splitlines()
    links = LinkCollector()
    links.feed(parts[1].get_content())
    assert "https://example.com/#/reset/token" in links.links
    client.login.assert_not_called()


def test_authentication_reads_password_file(monkeypatch, tmp_path):
    password = tmp_path / "password"
    password.write_text("secret\n")
    configure(monkeypatch, USERNAME="user", PASSWORD_FILE=str(password))
    client = MagicMock()
    connection = MagicMock()
    connection.__enter__.return_value = client
    monkeypatch.setattr(mail.smtplib, "SMTP", MagicMock(return_value=connection))
    mail.send_reset(mail.settings(), "user@example.com", "https://example.com/reset", 1735689605)
    client.login.assert_called_once_with("user", "secret")
    methods = [call[0] for call in client.method_calls]
    assert (
        methods.index("starttls")
        < methods.index("login")
        < methods.index("send_message")
    )


def test_failed_starttls_never_authenticates_or_sends(monkeypatch, tmp_path):
    password = tmp_path / "password"
    password.write_text("secret")
    configure(monkeypatch, USERNAME="user", PASSWORD_FILE=str(password))
    client = MagicMock()
    client.starttls.side_effect = ssl.SSLError("TLS failed")
    connection = MagicMock()
    connection.__enter__.return_value = client
    monkeypatch.setattr(mail.smtplib, "SMTP", MagicMock(return_value=connection))
    with pytest.raises(ssl.SSLError):
        mail.send_reset(
            mail.settings(), "user@example.com", "https://example.com/reset", 1735689605
        )
    client.login.assert_not_called()
    client.send_message.assert_not_called()
    connection.close.assert_called_once()


def test_quit_failure_after_delivery_does_not_raise_and_closes(monkeypatch):
    configure(monkeypatch)
    client = MagicMock()
    connection = MagicMock()
    connection.__enter__.return_value = client
    connection.__exit__.side_effect = smtplib.SMTPServerDisconnected("quit failed")
    monkeypatch.setattr(mail.smtplib, "SMTP", MagicMock(return_value=connection))
    mail.send_reset(mail.settings(), "user@example.com", "https://example.com/reset", 1735689605)
    client.send_message.assert_called_once()
    connection.close.assert_called_once()


@pytest.mark.parametrize(
    "recipient", ["bad", "user@example.com\nBcc: evil@example.com"]
)
def test_invalid_recipient_rejected_before_connecting(monkeypatch, recipient):
    configure(monkeypatch)
    factory = MagicMock()
    monkeypatch.setattr(mail.smtplib, "SMTP", factory)
    with pytest.raises(ValueError):
        mail.send_reset(mail.settings(), recipient, "https://example.com/reset", 1735689605)
    factory.assert_not_called()
