"""Part lookup construction."""

from .client import RateLimiter
from .digikey import DigiKey
from .kicad import KiCad
from .lookup import Lookup
from .mouser import Mouser

USER_LIMIT_PER_MINUTE = 10
USER_LIMIT_PER_DAY = 100


def create_lookup() -> Lookup:
    return Lookup([KiCad(), DigiKey(), Mouser()], RateLimiter(USER_LIMIT_PER_MINUTE, USER_LIMIT_PER_DAY))
