"""Observe startup and provision the guest with this launch's synthetic Wi-Fi credentials."""

SUBSCRIPTIONS = ("demo/#",)


def classify_uart(raw):
    return ("greeting", {}) if raw.strip() == b"hello" else ("other", {})


def view_message(message):
    return "other", None


def hello(context):
    context.expect(0, {"greeting"}, context.deadline - context.clock(), "greeting")
    context.step("greeted")
    wifi = context.secrets.provision["wifi"]
    context.send(f"{wifi['ssid']} {wifi['password']}\n".encode("ascii"), "wifi-configure")
    context.await_end()


SCENARIOS = {"hello": hello}
