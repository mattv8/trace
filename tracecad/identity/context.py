"""Request-scoped identity shared by HTTP handlers and hosted tools."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Principal:
    db: str = field(repr=False)
    user_id: str
    site_role: str
    source: str
    session_id: str | None = None
    client: str | None = None
    grant_id: str | None = None


_principal = ContextVar[Principal | None]("trace_principal", default=None)


def current() -> Principal | None:
    return _principal.get()


def require() -> Principal:
    principal = current()
    if not principal:
        raise PermissionError("Sign in required")
    return principal


@contextmanager
def bind(principal: Principal | None):
    token = _principal.set(principal)
    try:
        yield
    finally:
        _principal.reset(token)
