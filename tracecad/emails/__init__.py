"""Render transactional email messages."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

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


def password_reset(url: str, expires_at: int, expires_minutes: int) -> Message:
    return render_message(
        "password_reset",
        "Reset your Trace password",
        url=url,
        deadline=datetime.fromtimestamp(expires_at, UTC).strftime("%d %b %Y, %H:%M:%S UTC"),
        expires_minutes=expires_minutes,
    )


def project_shared(project_name: str, role: str, actor_name: str, url: str) -> Message:
    roles = {
        "viewer": ("Viewer", "inspect designs, revisions, job results, and artifacts"),
        "editor": ("Editor", "inspect designs, save revisions, and run jobs or simulations"),
    }
    if role not in roles:
        raise ValueError("Invalid role")
    label, description = roles[role]
    subject = f"Trace project shared: {project_name}".replace("\r", "").replace("\n", "")
    return render_message(
        "project_shared", subject, project_name=project_name, actor_name=actor_name,
        role_label=label, role_description=description, url=url,
    )


def project_transferred(project_name: str, actor_name: str, url: str) -> Message:
    subject = f"Trace project ownership transferred: {project_name}".replace("\r", "").replace("\n", "")
    return render_message(
        "project_transferred", subject, project_name=project_name, actor_name=actor_name, url=url,
    )
