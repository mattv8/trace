"""Fakes for the garage scenario tests: a virtual clock, a stateful stand-in for the firmware's UART and status
replies, an MQTT session, an uploader, and a runner that answers control requests. No sockets, no containers."""

import hashlib
import json
import threading
from pathlib import Path
from types import SimpleNamespace

from driver.entities import AVAILABILITY, ENTITIES
from driver.observe import classify_uart, view_message
from driver.updater import Fault, UploadResult, manifest
from netsim.context import Context
from netsim.control import ControlChannel
from netsim.observations import Observer
from netsim.peer import Message
from netsim.scenario import Scenario
from netsim.uart import UartLine, classify_line

SSID = "PlantedNet"
PASSWORD = "planted-passphrase-value"
# Each boot episode starts with the ROM reset banner, then the boot banner (the firmware writes both).
BOOT = b"rst:0x1 (POWERON_RESET),boot:0x12 (SPI_FAST_FLASH_BOOT)"
BOOT_BANNER = b"ets Jun  8 2016 00:22:57"
PROVISION = {"command": "configure", "wifi": {"ssid": SSID, "password": PASSWORD},
             "mqtt": {"host": "broker.netsim.test", "port": 8883, "user": "device",
                      "password": "planted-board-password-0001", "ca": "x"},
             "ota": {"token": "cd" * 32, "cert": "x", "key": "x"}, "ntp": "ntp.netsim.test"}


# What this firmware prints after each boot. The lengths and the number of lines are an assumption, taken from the
# boot output measured on the emulator image; the text is synthetic, so that each line classifies as it does in the
# measured output and no firmware text is copied. After each boot: seven lines of class other; the first boot has one
# more other line after its psram error; each boot has one IDF psram error line; after the second boot a block of
# four other lines and the one OTA diagnostic line (the manifest message, with its LF: 53 bytes).
BOOT_OTHER_LENGTHS = (25, 72, 22, 25, 26, 25, 17)
PSRAM_DELAY_S = (1.0, 5.0)  # the psram line after each boot, from the episode's reset banner
PSRAM_VIRTUAL_MS = (502, 3826)
FIRST_BOOT_EXTRA_OTHER = 68
OTA_BLOCK_DELAY_S = 13.3  # after the second boot's reset banner
OTA_BLOCK_OTHER_LENGTHS = (97, 48, 57, 50)
OTA_LINE = b"OTA: manifest download failed; check network and TLS\n"  # 53 bytes with its LF
# The topics every real run publishes after discovery (the diagnostics and the update state), with synthetic payloads.
DIAGNOSTICS = {
    "garage/controller/diagnostics/firmware": b"1.1.0",
    "garage/controller/diagnostics/ip": b"10.0.0.5",
    "garage/controller/diagnostics/reset_reason": b"1",
    "garage/controller/diagnostics/rssi": b"-50",
    "garage/controller/diagnostics/uptime": b"12",
}
UPDATE_STATE = (b'{"in_progress": false, "installed_version": "1.1.0", "latest_version": "1.1.0"}',)
JOIN_DELAY_S = 15.0  # the real provisioning run: the first joined status came about 15 s after the configure restart
REPLY_DELAY_S = 0.05  # every UART reply comes this long after its send (the real firmware never answers at once)
UPLOAD_DELAY_S = 0.05  # an upload's result comes this long after its attempt
RECONNECT_DELAY_S = 20.0  # the broker session after a start request (the first real broker-restart: about 24 s)
AVAILABILITY_ONLINE_DELAY_S = 3.3  # the real run: offline at discovery, online 3.3 s later, offline at the end


def discovery_configs() -> dict:
    configs = {}
    for topic, entity in ENTITIES.items():
        kind = topic.split("/")[1]
        name = entity.removeprefix("garage_controller_")
        config = {"name": entity, "unique_id": entity, "availability_topic": AVAILABILITY,
                  "device": {"identifiers": ["garage_controller"], "name": "Garage controller"}}
        if kind == "button":
            config.update(command_topic=f"garage/controller/command/{name}", payload_press="PRESS")
        elif kind == "sensor":
            config.update(state_topic=f"garage/controller/diagnostics/{name}", entity_category="diagnostic")
        else:
            config.update(device_class="firmware", state_topic="garage/controller/update/1.2.3/state",
                          command_topic="garage/controller/command/update", payload_install="INSTALL:1.2.3")
        configs[topic] = config
    return configs


def discovery_messages() -> list[Message]:
    return [
        Message(topic, json.dumps(config).encode(), 1 if topic.split("/")[1] == "update" else 0, True)
        for topic, config in discovery_configs().items()
    ]


class World:
    """Virtual time, the firmware's replies, and the runner's control answers."""

    def __init__(self, end_at: float, *, silent: bool = False, ready_at: float = 0.0,
                 first_banner_at: float | None = 0.0, boot_banner_first: bool = True, reset_delay: float = 0.02,
                 silent_time: bool = False, join_delay: float = JOIN_DELAY_S, ip_lag: float = 0.0,
                 mute_status: tuple[float, float] | None = None):
        """first_banner_at: when the first boot episode's lines appear (None: never). boot_banner_first: each later
        boot's boot-banner line comes before its reset banner, reset_delay seconds apart (the ordering the spec's
        boot grammar must not be fooled by)."""
        self.now = 0.0
        self.silent_time = silent_time  # the NTP-silent profile: the firmware never reaches MQTT
        self.join_delay = join_delay  # seconds from the configure restart to the Wi-Fi join (real provisioning: about 15 s)
        self.ip_lag = ip_lag  # seconds from the join to an address (a connected status with no address)
        self.mute_status = mute_status  # (from, until): status requests in this window get no answer
        self.joined_at: float | None = None
        self.mute_windows: list[tuple[float, float]] = [mute_status] if mute_status else []
        self.session_up_at = 0.0  # the observer's and the guest's MQTT session is up from this time
        self._traffic_sent = False
        self.broker_up = True  # the fake broker: a stop-broker control takes it down, start-broker brings it back clean
        self.observer_events: list[tuple[str, int | None, float]] = []  # the observer's session rows, in order
        self.observer_session = None
        self.sent_at: list[float] = []  # the time of each UART send the firmware received
        self._boot_banner_first = boot_banner_first
        self._reset_delay = reset_delay
        self._pending: list[tuple[float, bytes]] = []
        self.end_at = end_at
        self.silent = silent
        self.ready_at = ready_at
        self.version = "1.1.0"
        self.lines: list = []
        self.boot_times: list[float] = []  # the time of each boot episode's reset banner
        if first_banner_at is not None:
            self._boot_at(first_banner_at)
            self._flush()
        self.scheduled: list[tuple[float, Message]] = []
        self.subscribers: list[list[Message]] = []  # one delivery queue per subscribed session
        self.retained: dict[str, Message] = {}
        self.published: list[tuple[float, str, bytes, int | None]] = []
        self.control_dir: Path | None = None
        self.answer_control = True  # False: no runner answers control requests
        self.control_exit = 0
        self.uploads: list[tuple[str, object]] = []
        self.upload_targets: list[str] = []  # the target each upload was signed with
        self.manifests: list[bytes] = []  # the signed manifest text of each upload, as the upload client builds it
        self.upload_results: list[UploadResult] = []
        self.upload_duration = 0.0
        self.busy = False
        self.transport_error: str | None = None
        self.image_key = "release"  # the key compiled into the image under test
        self.signing_key = "simulator"  # the key the driver signs uploads with

    def __call__(self) -> float:
        return self.now

    def schedule(self, at: float, message: Message) -> None:
        self.scheduled.append((at, message))

    def sleep(self, seconds: float) -> None:
        """Advance virtual time. Each scheduled delivery happens at its own instant, and the
        receiving session stamps it with that instant (the receipt time)."""
        target = self.now + seconds
        while True:
            due = [(at, message) for at, message in self.scheduled if at <= target]
            if not due:
                break
            at, message = min(due, key=lambda item: item[0])
            self.scheduled.remove((at, message))
            self.now = max(self.now, at)
            self._deliver(message)
        self.now = target
        self._flush_observer_events()
        self._flush()
        self._answer_control()

    def schedule_join_discovery(self, at: float) -> None:
        """The configs, the availability offline and the online, after the join (the real firmware publishes them then)."""
        for message in discovery_messages():
            self.schedule(at, message)
        self.schedule(at, Message(AVAILABILITY, b"offline", 0, False))
        self.schedule(at + AVAILABILITY_ONLINE_DELAY_S, Message(AVAILABILITY, b"online", 0, False))
        # the update state's baseline, in_progress false, before the update probes
        self.schedule(at + 0.05, Message("garage/controller/update/1.1.0/state", UPDATE_STATE[0], 1, False))

    def _deliver(self, message: Message) -> None:
        self._flush_observer_events()
        if not self.broker_up:
            return  # a stopped broker delivers nothing
        # A broker stores a retained publication and delivers it live to an existing
        # subscriber with the retain flag clear (MQTT 3.1.1 3.3.1.3; the flag is set only
        # on delivery of a stored message to a subscriber that subscribes afterwards).
        if message.retain:
            self.retained[message.topic] = message
        for queue in self.subscribers:
            queue.append(Message(message.topic, message.payload, message.qos, False, received_at=self.now))

    def _flush_observer_events(self) -> None:
        if self.observer_session is None:
            return
        due = sorted((event for event in self.observer_events if event[2] <= self.now), key=lambda event: event[2])
        self.observer_events = [event for event in self.observer_events if event[2] > self.now]
        for event in due:
            self.observer_session.add_event(event)

    def respond(self, data: bytes) -> None:
        """The firmware's reply to one UART line; nothing when silent."""
        self.sent_at.append(self.now)
        if self.silent or self.now < self.ready_at:
            return
        if data == b'{"command":"status"}\n' and any(a <= self.now < b for a, b in self.mute_windows):
            return
        if b'"command": "configure"' in data and b'"ssid"' in data:
            self._emit(b'{"ok":true}')
            self.joined_at = self.now + self.join_delay
            self.session_up_at = self.joined_at  # the broker session comes with the join
            if not self.silent_time:
                self.schedule_join_discovery(self.joined_at)
            self.mute_windows.append((self.now, self.now + 4.0))  # the restart's readiness stretch: unanswered probes
            self._reboot()
        elif data == b'{"command":"status"}\n':
            self._emit(self._status())
            session = self.broker_up and self.now >= self.session_up_at and not self.silent_time
            if session and not self._traffic_sent:  # a diagnostic publication lands between this poll and its reply, once
                self._traffic_sent = True
                self.schedule(self.now + 0.02, Message("garage/controller/diagnostics/rssi", b"-50", 0, False))
        elif len(data.rstrip(b"\n")) > 16384:
            # the firmware overflows on a character after 16384 (device_config.cpp:243)
            self._emit(b'{"error":"too_large"}')
        else:
            self._emit(b'{"error":"invalid"}')

    def _reboot(self) -> None:
        self._boot_at(self.now + 2 * REPLY_DELAY_S)  # after the reply-ok that the configure line gets
        self._flush()

    def _boot_at(self, at: float) -> None:
        """One boot episode's lines, written at their times (the reset banner marks the episode), with the lines every
        real boot prints: the other lines, the psram error line, and on the second boot the OTA block."""
        episode = len(self.boot_times)
        self.boot_times.append(at)
        if self._boot_banner_first:
            self._pending.append((at, BOOT_BANNER))
            self._pending.append((at + self._reset_delay, BOOT))
            reset_at = at + self._reset_delay
        else:
            self._pending.append((at, BOOT))
            self._pending.append((at, BOOT_BANNER))
            reset_at = at
        for k, length in enumerate(BOOT_OTHER_LENGTHS):
            self._pending.append((reset_at + 0.01 + 0.002 * k, b"x" * length))
        if episode < len(PSRAM_DELAY_S):
            psram_at = reset_at + PSRAM_DELAY_S[episode]
            prefix = f"E ({PSRAM_VIRTUAL_MS[episode]}) psram: ".encode()
            self._pending.append((psram_at, prefix + b"x" * ((47, 48)[episode] - len(prefix))))
            if episode == 0:
                self._pending.append((psram_at + 0.2, b"x" * FIRST_BOOT_EXTRA_OTHER))
        if episode == 1 and not self.silent_time:
            block_at = reset_at + OTA_BLOCK_DELAY_S
            for k, length in enumerate(OTA_BLOCK_OTHER_LENGTHS):
                self._pending.append((block_at + 0.005 * k, b"x" * length))
            self._pending.append((block_at + 0.02, OTA_LINE))

    def _flush(self) -> None:
        due = sorted((item for item in self._pending if item[0] <= self.now), key=lambda item: item[0])
        self._pending = [item for item in self._pending if item[0] > self.now]
        for at, raw in due:
            self.lines.append(_line(raw, at))

    def _emit(self, raw: bytes) -> None:
        """A UART reply: it is written REPLY_DELAY_S after the send that caused it."""
        self._pending.append((self.now + REPLY_DELAY_S, raw))

    def _status(self) -> bytes:
        joined = self.joined_at is not None and self.now >= self.joined_at
        addressed = joined and self.now >= self.joined_at + self.ip_lag
        session = joined and self.broker_up and self.now >= self.session_up_at
        return json.dumps({"connected": joined, "ip": "10.0.0.5" if addressed else "0.0.0.0",
                           "version": self.version, "mqtt": session and not self.silent_time,
                           "ota_pending": False, "ota_healthy": True, "relay_ready": joined}).encode()

    def _answer_control(self) -> None:
        if self.control_dir is None or not self.answer_control:
            return
        for request in sorted(self.control_dir.glob("*.request")):
            done = request.with_suffix(".done")
            if not done.exists():
                action = json.loads(request.read_text())["action"]
                if action == "stop-broker":
                    self.broker_up = False
                    self.observer_events.append(("disconnected", None, self.now))
                elif action == "start-broker":
                    self.broker_up = True
                    self.retained.clear()  # a clean restart keeps no retained state
                    up = self.now + RECONNECT_DELAY_S
                    self.session_up_at = up
                    self.observer_events.append(("connected", None, up))
                    self.observer_events.append(("subscribed", None, up + 0.001))
                    for message in discovery_messages():  # the firmware publishes its configs again on reconnect
                        self.schedule(up, message)
                    # then the firmware's own online, its diagnostics and its update state: after the full set
                    self.schedule(up + 0.5, Message(AVAILABILITY, b"online", 0, False))
                    for topic, payload in DIAGNOSTICS.items():
                        self.schedule(up + 0.6, Message(topic, payload, 0, False))
                    self.schedule(up + 0.7, Message("garage/controller/update/1.1.0/state", UPDATE_STATE[0], 1, False))
                done.write_text(json.dumps({"exit": self.control_exit}))


class FakeUart:
    def __init__(self, world: World):
        self._world = world
        self._seen = 0

    def send(self, data: bytes) -> None:
        self._world.respond(data)

    def drain(self):
        new = self._world.lines[self._seen:]
        self._seen = len(self._world.lines)
        return new

    @property
    def ended(self) -> bool:
        return self._world.now >= self._world.end_at

    @property
    def failed(self) -> bool:
        return False  # the fake's end is always an end of file

    @property
    def ended_at(self) -> float | None:
        return self._world.end_at if self.ended else None


class _MessageQueue(list):
    def __init__(self, arrivals):
        super().__init__()
        self._arrivals = arrivals

    def append(self, message):
        super().append(message)
        self._arrivals.append(("message", message))


class FakeSession:
    """A subscribed session. It receives the retained messages stored when it subscribes
    (retain flag set) and every live delivery after that (retain flag clear), as a broker does."""

    def __init__(self, world: World, protocol: str, primary: bool):
        self._world = world
        self._protocol = protocol
        self._arrivals = []
        self._queue = _MessageQueue(self._arrivals)
        events = [("connected", None, world.now), ("subscribed", None, world.now)]
        self._covered = True
        self._coverage_generation = 0
        if primary:
            world.observer_session = self
            world.observer_events.extend(events)
            world._flush_observer_events()
        else:
            for event in events:
                self.add_event(event)
        for message in world.retained.values():
            self._queue.append(Message(message.topic, message.payload, message.qos, True, received_at=world.now))
        world.subscribers.append(self._queue)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def publish(self, topic, payload, *, qos=0, retain=False):
        # the broker delivers the driver's own homeassistant/ publications back to its subscribed session, as a
        # real run shows (its homeassistant/status receipt is an "other" row)
        if topic.startswith("homeassistant/") and not retain:
            for queue in self._world.subscribers:
                queue.append(Message(topic, payload, qos, False, received_at=self._world.now))
        # the broker's ACL refuses retained publications except the observer's own sentinel
        sentinel = topic.startswith("netsim/sentinel/")
        refused = retain and not sentinel
        if retain and not refused:
            self._world.retained[topic] = Message(topic, payload, qos, True, received_at=self._world.now)
        # MQTT 5 at QoS 1 gives the acknowledgement's code: 0 accepted, 135 refused; 3.1.1 gives none
        reason = (135 if refused else 0) if self._protocol == "5" and qos == 1 else None
        self._world.published.append((self._world.now, topic, payload, reason))
        return reason

    def add_event(self, item):
        event, _code, _at = item
        if event in ("connected", "disconnected"):
            self._covered = False
            self._coverage_generation += 1
        elif event == "subscribed":
            self._covered = True
        self._arrivals.append(("event", item))

    def drain_arrivals(self):
        self._world._flush_observer_events()
        arrivals = self._arrivals[:]
        self._arrivals.clear()
        self._queue.clear()
        return arrivals

    def subscription_state(self) -> tuple[bool, int]:
        return self._covered, self._coverage_generation

    def follow(self, topic: str) -> int:
        """A later subscription: the broker delivers the topic's retained message to it (retain flag set)."""
        for message in self._world.retained.values():
            if message.topic == topic:
                self._queue.append(Message(message.topic, message.payload, message.qos, True,
                                           received_at=self._world.now))
        return 1


SLOT_BYTES = 0x1E0000


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def endpoint(world: "World", *, token_ok: bool, headers_present: bool, version: str, size: int,
             signed_by: str, digest_ok: bool, cut: bool) -> tuple[int, str]:
    """The firmware's answer to one upload, in the firmware's order of checks.

    updater.cpp:41-66: token (401), request length and the three manifest headers (400
    "Invalid manifest"); image.cpp:69-118: version well formed and newer, then the
    signature under the key compiled into the image (both 400 "Invalid manifest"), then the
    busy lock (409), the partition size (400 "Invalid manifest"), the maintenance lock (409),
    and only then the body and digest (400 "Firmware verification failed"). An image
    signed with any key other than the compiled one fails at the signature, before the size,
    digest, version lock or body checks are reached."""
    if not token_ok:
        return 401, "Unauthorized"
    if not headers_present or size <= 0:
        return 400, "Invalid manifest"
    try:
        newer = _version_tuple(version) > _version_tuple(world.version)
    except ValueError:
        newer = False
    if not newer:
        return 400, "Invalid manifest"
    if signed_by != world.image_key:
        return 400, "Invalid manifest"
    if world.busy:
        return 409, "Relay unavailable or image pending verification"
    if size > SLOT_BYTES:
        return 400, "Invalid manifest"
    if cut or not digest_ok:
        return 400, "Firmware verification failed"
    return 200, "Update accepted; restarting"


class FakeUploader:
    """Sends an upload through the firmware's checks; the answer is the firmware's, not a script's."""

    def __init__(self, world: World):
        self._world = world

    def upload(self, image: bytes, version: str, *, fault=None, target: str) -> UploadResult:
        world = self._world
        world.upload_targets.append(target)
        world.manifests.append(manifest(version, len(image), hashlib.sha256(image).hexdigest(), target))
        world.uploads.append((version, fault))
        world.sleep(world.upload_duration)  # the upload takes time; deliveries happen meanwhile
        if world.transport_error is not None:
            return UploadResult(None, "", world.transport_error)
        signed_by = world.signing_key
        if fault in (Fault.BAD_SIGNATURE, Fault.SIZE_MISMATCH):
            signed_by = "tampered"
        status, body = endpoint(
            world,
            token_ok=fault != Fault.WRONG_TOKEN,
            headers_present=fault != Fault.MISSING_HEADERS,
            version=version,
            size=len(image),
            signed_by=signed_by,
            digest_ok=fault != Fault.DIGEST_MISMATCH,
            cut=fault == Fault.CUT_UPLOAD,
        )
        return UploadResult(status, body, None)


def add_discovery(world: World, at: float = 5.0) -> None:
    """The discovery of a world with no join (the silent-NTP profile publishes none, so this is for tests of a stand-alone
    discovery set)."""
    for message in discovery_messages():
        world.schedule(at, message)
    world.schedule(at, Message(AVAILABILITY, b"offline", 0, False))  # real: offline at discovery, then online
    world.schedule(at + AVAILABILITY_ONLINE_DELAY_S, Message(AVAILABILITY, b"online", 0, False))
    for topic, payload in DIAGNOSTICS.items():
        world.schedule(at + 0.01, Message(topic, payload, 0, False))
    world.schedule(at + 0.02, Message("garage/controller/update/1.1.0/state", UPDATE_STATE[0], 1, False))
    world.schedule(world.end_at - 0.5, Message(AVAILABILITY, b"offline", 0, False))  # real: offline at the end


def build(tmp_path: Path, world: World, scenario_id: str = "provisioning",
          manifest_target: str = "some-board.v2") -> Context:
    observer = Observer(tmp_path / "observations.jsonl", forbidden=(SSID, PASSWORD), view_message=view_message,
                        clock=world)
    world.control_dir = tmp_path / "control"
    secrets = SimpleNamespace(provision=PROVISION, ota_token="cd" * 32, device_cert=None, signing_key=None)
    return Context(
        observer=observer,
        uart=FakeUart(world),
        peer=FakeSession(world, "3.1.1", primary=True),
        control=ControlChannel(world.control_dir, observer),
        clock=world,
        sleep=world.sleep,
        deadline=world.now + 10_000,
        scenario=Scenario(scenario_id, int(world.end_at * 1e9), "0" * 64, "1.1.0", manifest_target),
        secrets=secrets,
        device_host="garage-controller.local",
        arrival_lock=threading.RLock(),
    )


def _line(raw: bytes, at: float) -> UartLine:
    cls, virtual_ms, fields = classify_line(raw, classify_uart)
    return UartLine(cls, virtual_ms, fields, len(raw), at)


def read_observations(tmp_path: Path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "observations.jsonl").read_text().splitlines()]


def steps(records: list[dict]) -> list[str]:
    return [record["name"] for record in records if record["kind"] == "step"]


def _delayed_upload(original):
    """Wraps the fake uploader: a result comes UPLOAD_DELAY_S after its attempt (the real upload never answers at once)."""
    def upload(self, image: bytes, version: str, *, fault=None, target: str) -> UploadResult:
        result = original(self, image, version, fault=fault, target=target)
        self._world.sleep(UPLOAD_DELAY_S)
        return result
    return upload


FakeUploader.upload = _delayed_upload(FakeUploader.upload)
