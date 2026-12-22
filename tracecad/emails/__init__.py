"""Render transactional email messages."""

from dataclasses import dataclass, field

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape


@dataclass(frozen=True)
class Message:
    subject: str
    text: str = field(repr=False)
    html: str = field(repr=False)


_environment = Environment(
    loader=PackageLoader("tracecad.emails", "templates"),
    autoescape=select_autoescape(enabled_extensions=("html",)),
    undefined=StrictUndefined,
)


def render_message(template: str, subject: str, **context: object) -> Message:
    """Render both variants of a trusted internal template."""
    context["subject"] = subject
    return Message(
        subject=subject,
        text=_environment.get_template(f"{template}.txt").render(context),
        html=_environment.get_template(f"{template}.html").render(context),
    )


def password_reset(url: str, expires_minutes: int) -> Message:
    return render_message(
        "password_reset",
        "Reset your Trace password",
        url=url,
        expires_minutes=expires_minutes,
    )
