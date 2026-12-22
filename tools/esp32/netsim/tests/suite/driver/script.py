"""Scripts of the test fixture suite. A fixture for the simulator's general code, not for any device."""

from collections.abc import Callable

SUBSCRIPTIONS = ("acme/widget/#",)
STATE_TOPIC = "acme/widget/state"


def classify_uart(raw: bytes) -> tuple[str, dict]:
    text = raw.strip()
    if text == b"OK":
        return "reply", {}
    if text.startswith(b"T "):
        return "tick", {"virtual_ms": int(text[2:])}
    return "other", {}


def view_message(message) -> tuple[str, object]:
    if message.topic == STATE_TOPIC:
        return STATE_TOPIC, message.payload.decode("ascii", errors="replace")
    return "other", None


def _hello(ctx) -> None:
    ctx.publish(STATE_TOPIC, b"up", retain=True)
    ctx.step("published")
    ctx.await_end()


SCENARIOS: dict[str, Callable] = {"hello": _hello}
