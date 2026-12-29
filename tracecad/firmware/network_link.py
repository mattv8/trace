"""Bounded QEMU socket network transport for one virtual peer."""

import socket
import stat
import struct

from tracecad.firmware.peer import Peer
from tracecad.firmware.virtual_lan import VirtualLan

MAX_FRAME = 1600
MAX_FRAMES = 100_000
MAX_QUEUED = 64 * 1024


def make_peer(config: object) -> Peer:
    if type(config) is not dict or set(config) != {"hostname", "path", "message"}:
        raise ValueError("invalid peer")
    for name, limit in (("hostname", 100), ("path", 100), ("message", 256)):
        value = config[name]
        if type(value) is not str or not value.isascii() or len(value) > limit:
            raise ValueError("invalid peer")
    return Peer(config["hostname"], config["message"], config["path"], 80)


def _tap_size(folder) -> int:
    info = folder.stat("tap.txt")
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise ValueError("invalid tap")
    return info.st_size if info is not None else 0


class Link:
    def __init__(self, connection: socket.socket, peer: Peer):
        self.connection = connection
        self.connection.setblocking(False)
        self.lan = VirtualLan(peer)
        self.incoming = bytearray()
        self.outgoing = bytearray()
        self.frames = 0
        self.message_tap_bytes = None
        self.handoff_end_bytes = None
        self._handoff_remaining = None
        self.closed = False

    @property
    def has_frame(self) -> bool:
        if len(self.incoming) < 4:
            return False
        size = struct.unpack("!I", self.incoming[:4])[0]
        return not 14 <= size <= MAX_FRAME or len(self.incoming) >= size + 4

    def service(self, folder) -> None:
        if self.closed:
            return
        try:
            data = self.connection.recv(MAX_QUEUED)
        except BlockingIOError:
            data = None
        if data == b"":
            self.closed = True
            return
        if data:
            self.incoming.extend(data)
        if len(self.incoming) > MAX_QUEUED:
            raise ValueError("peer input limit")
        for _ in range(64):
            if len(self.incoming) < 4:
                break
            size = struct.unpack("!I", self.incoming[:4])[0]
            if not 14 <= size <= MAX_FRAME:
                raise ValueError("invalid frame length")
            if len(self.incoming) < size + 4:
                break
            frame = bytes(self.incoming[4:size + 4])
            del self.incoming[:size + 4]
            self.frames += 1
            if self.frames > MAX_FRAMES:
                raise ValueError("peer frame limit")
            before = self.lan.peer.report()["upgrade_count"]
            replies = self.lan.receive(frame)
            for reply in replies:
                if not 14 <= len(reply) <= MAX_FRAME or len(self.outgoing) + len(reply) + 4 > MAX_QUEUED:
                    raise ValueError("peer output limit")
                self.outgoing.extend(struct.pack("!I", len(reply)) + reply)
            if before == 0 and self.lan.peer.report()["upgrade_count"] > 0 and replies:
                self._handoff_remaining = len(self.outgoing)
        if self.outgoing:
            tap_bytes = _tap_size(folder) if self._handoff_remaining is not None else None
            try:
                sent = self.connection.send(self.outgoing)
            except BlockingIOError:
                sent = 0
            del self.outgoing[:sent]
            if self._handoff_remaining is not None:
                self._handoff_remaining -= sent
                if self._handoff_remaining <= 0:
                    self.message_tap_bytes = tap_bytes
                    self.handoff_end_bytes = _tap_size(folder)
                    self._handoff_remaining = None

    def report(self) -> dict:
        return {**self.lan.peer.report(), "message_tap_bytes": self.message_tap_bytes,
                "handoff_end_bytes": self.handoff_end_bytes}
