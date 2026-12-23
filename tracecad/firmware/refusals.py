"""Refusals a person can act on: a fixed sentence and a stable code."""


class Refusal(ValueError):
    """A request refused for a reason the caller can fix; answered with HTTP 400."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Conflict(RuntimeError):
    """A request refused because of the state it met; answered with HTTP 409."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
