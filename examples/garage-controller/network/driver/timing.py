"""Timing values of the garage controller's scenarios, each with what it is for and why it has its value.

Every script takes its durations from here. The runner never sends a duration. The general waits are in netsim.timing.
"""

from netsim.timing import Constant

CONSTANTS = (
    Constant("ratio_max", 1.0, "virtual s per wall s",
             "an assumed upper bound: the emulator's idle time follows the wall clock; whole runs "
             "measured on the development host took 1.15 to 1.22 wall seconds per virtual second; nothing enforces this "
             "bound, and a run whose UART ends before the cutoff stops the driver (see the silent-time-server script)"),
    Constant("observation_margin", 10, "s (wall)",
             "the silent-time-server observation stops its polls this long before the cutoff's end; the stretch between "
             "observation-ended and the end of the UART has no status sample (about 100 of 690 wall seconds in a measured "
             "600 s run), and a receipt in it is still written"),
    Constant("status_poll", 10, "s (wall)",
             "how often the driver asks for status between evidence points; the firmware's status replies in the real "
             "runs came about every 10 s"),
    Constant("upload_pause", 3, "s (wall)",
             "how long the update refusals wait after each refused upload before the next, so that each refusal settles "
             "on the device"),
    Constant("uart_probe", 3, "s (wall)",
             "how long one status probe waits for its answer: a status line was answered within 0.4 s once the UART "
             "loop ran, so 3 s allows a slower answer"),
    Constant("sentinel_delivery", 10, "s (wall)",
             "how long the broker restart waits for the retained sentinel to come back to its own subscription; later "
             "than this the outcome is unverified"),
    Constant("broker_hold", 100, "s (wall)",
             "the host-side hold between the broker's stop being done and the start request, long enough for the "
             "firmware to notice the outage before the broker returns"),
    Constant("broker_recovery", 120, "s (wall)",
             "five times the reconnect of the measured broker-restart run (about 24 s from the start request to the "
             "session); polls stop at this limit and the evaluation reads what they showed"),
    Constant("evidence_poll", 5, "s (wall)",
             "the window in which an evidence poll must be answered by a status line; an unanswered poll aborts the "
             "script. A bounded loop sends a request only when its sent-row cutoff plus the entire answer window fits "
             "within the bound. Chosen: several times the 0.4 s answer time measured once the UART loop ran"),
    Constant("subscription_hold", 2, "s (wall)",
             "the continuous subscription coverage the broker restart requires before it checks the sentinel. Chosen; "
             "not measured"),
    Constant("reply_wait", 10, "s (wall)",
             "how long a negative provisioning case waits for its reply. Chosen; not measured"),
    Constant("negative_spacing", 1, "s (wall)",
             "the pause after each negative case's reply, so that a second reply to the same line would be seen. "
             "Chosen; not measured"),
    Constant("configure_reply", 30, "s (wall)",
             "how long the configure line waits for its ok reply. Chosen; not measured"),
    Constant("restart_banner", 60, "s (wall)",
             "how long the restart after a configure waits for the reset banner; the first boot's banner came about "
             "1.7 s after launch in the real runs, and this bound is far longer. Chosen; not measured"),
    Constant("wifi_wait", 120, "s (wall)",
             "how long a script waits for Wi-Fi to connect and an address to be assigned. Chosen; not measured"),
    Constant("baseline_wait", 120, "s (wall)",
             "how long a script waits for the verified baseline status (connected, addressed, joined, running version) "
             "before its first action. Chosen; not measured"),
    Constant("resubscribe_wait", 300, "s (wall)",
             "how long the broker restart waits after the broker's start for the observer's full subscription again. "
             "Chosen; not measured"),
    Constant("discovery_republish_wait", 300, "s (wall)",
             "how long the broker restart waits for the discovery configurations after the broker's restart. Chosen; "
             "not measured"),
    Constant("final_status_wait", 60, "s (wall)",
             "how long the update refusals wait for the status after their refusals. Chosen; not measured"),
    Constant("discovery_wait", 240, "s (wall)",
             "how long a script waits for the nine discovery configurations. Chosen; not measured"),
)

BY_NAME = {constant.name: constant for constant in CONSTANTS}


def value(name: str) -> float:
    return BY_NAME[name].value
