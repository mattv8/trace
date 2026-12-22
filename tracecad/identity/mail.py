"""SMTP delivery for password recovery."""

import os
import re
import smtplib
import ssl
from contextlib import suppress
from dataclasses import dataclass, field
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    security: str
    sender: str
    username: str | None = field(default=None, repr=False)
    password_file: str | None = field(default=None, repr=False)
    domain: str | None = None
    authentication: str = "auto"


def _address(value: str) -> str:
    try:
        address = Address(addr_spec=value)
        if not address.username or not address.domain or address.addr_spec != value:
            raise ValueError
    except (ValueError, IndexError, HeaderParseError):
        raise ValueError("Invalid email address") from None
    return address.addr_spec


def _password(path: str) -> str:
    try:
        file = Path(path)
        if not file.is_file():
            raise ValueError
        password = file.read_text(encoding="utf-8").rstrip("\r\n")
        if not password:
            raise ValueError
        return password
    except (OSError, UnicodeError, ValueError):
        raise ValueError("Unusable SMTP password file") from None


def settings() -> Settings | None:
    host = os.environ.get("TRACE_SMTP_HOST", "").strip()
    if not host:
        return None
    security = os.environ.get("TRACE_SMTP_SECURITY", "starttls")
    if security not in ("starttls", "tls"):
        raise ValueError("Invalid SMTP security mode")
    try:
        port = int(
            os.environ.get("TRACE_SMTP_PORT") or ("465" if security == "tls" else "587")
        )
    except ValueError as exc:
        raise ValueError("Invalid SMTP port") from exc
    if not 1 <= port <= 65535:
        raise ValueError("Invalid SMTP port")
    sender = _address(os.environ.get("TRACE_SMTP_FROM", ""))
    username = os.environ.get("TRACE_SMTP_USERNAME") or None
    password_file = os.environ.get("TRACE_SMTP_PASSWORD_FILE") or None
    if bool(username) != bool(password_file):
        raise ValueError("SMTP username and password file must both be set")
    if password_file:
        _password(password_file)
    domain = os.environ.get("TRACE_SMTP_DOMAIN") or None
    if domain:
        domain = domain.removesuffix(".")
        labels = domain.split(".")
        if len(domain) > 253 or any(
            not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in labels
        ):
            raise ValueError("Invalid SMTP domain")
    authentication = os.environ.get("TRACE_SMTP_AUTHENTICATION") or "auto"
    if authentication not in ("auto", "plain"):
        raise ValueError("Invalid SMTP authentication mode")
    if authentication == "plain" and not username:
        raise ValueError("SMTP PLAIN authentication requires credentials")
    return Settings(
        host, port, security, sender, username, password_file, domain, authentication
    )


def send_reset(settings: Settings, recipient: str, url: str) -> None:
    recipient = _address(recipient)
    sender = _address(settings.sender)
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = "Reset your Trace password"
    message.set_content(
        "Use this link to reset your Trace password:\n\n"
        f"{url}\n\n"
        "This link expires in 30 minutes and can only be used once. "
        "If you did not request a password reset, please ignore this email.\n"
    )

    context = ssl.create_default_context()
    if settings.security == "tls":
        connection = smtplib.SMTP_SSL(
            settings.host,
            settings.port,
            timeout=10,
            context=context,
            local_hostname=settings.domain,
        )
    elif settings.security == "starttls":
        connection = smtplib.SMTP(
            settings.host, settings.port, timeout=10, local_hostname=settings.domain
        )
    else:
        raise ValueError("Invalid SMTP security mode")
    sent = False
    try:
        with connection as client:
            if settings.security == "starttls":
                client.starttls(context=context)
            if settings.username and settings.password_file:
                if settings.authentication == "plain":
                    code, _ = client.ehlo()
                    mechanisms = client.esmtp_features.get("auth", "").upper().split()
                    if code != 250 or "PLAIN" not in mechanisms:
                        raise smtplib.SMTPNotSupportedError(
                            "SMTP AUTH PLAIN unavailable"
                        )
                    client.user = settings.username
                    client.password = _password(settings.password_file)
                    client.auth("PLAIN", client.auth_plain)
                else:
                    client.login(settings.username, _password(settings.password_file))
            client.send_message(message)
            sent = True
    except (smtplib.SMTPException, OSError):
        if not sent:
            raise
    finally:
        with suppress(OSError, smtplib.SMTPException):
            connection.close()
