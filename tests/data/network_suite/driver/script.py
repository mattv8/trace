"""The demo sensor's driver: wait for its greeting on the UART, then observe to the end."""

SUBSCRIPTIONS = ("demo/#",)


def classify_uart(raw):
    return ("greeting", {}) if raw.strip() == b"hello" else ("other", {})


def view_message(message):
    return "other", None


def hello(context):
    context.expect(0, {"greeting"}, context.deadline - context.clock(), "greeting")
    context.step("greeted")
    context.await_end()


SCENARIOS = {"hello": hello}
