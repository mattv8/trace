"""Bounded, in-process DNS and WebSocket peer for firmware experiments."""

import base64
import binascii
import hashlib
import re
import struct

_DNS_LIMIT = 512
_HTTP_LIMIT = 8192
_MESSAGE_LIMIT = 65535
_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\Z")
_HEADER_NAME = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_BAD_REQUEST = b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"


class Peer:
    """One experiment's deterministic peer; the caller owns all transport."""

    def __init__(self, hostname: str, message: str, path: str, port: int):
        if (
            len(hostname) > 253
            or not hostname
            or any(not _LABEL.fullmatch(label) for label in hostname.split("."))
        ):
            raise ValueError("invalid hostname")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("invalid port")
        if not path.startswith("/") or any(ord(c) < 33 or ord(c) > 126 for c in path):
            raise ValueError("invalid path")
        payload = message.encode("utf-8")
        if len(payload) > _MESSAGE_LIMIT:
            raise ValueError("message too long")
        self.hostname = hostname.lower()
        self.path = path
        self.port = port
        self._message = payload
        self._dns_count = 0
        self._dns_answer_count = 0
        self._upgrade_count = 0
        self._observed_host: str | None = None

    def dns(self, query: bytes) -> bytes:
        self._dns_count += 1
        if len(query) < 17 or len(query) > _DNS_LIMIT:
            return b""
        ident, flags, questions, answers, authority, additional = struct.unpack("!6H", query[:12])
        if flags & 0xF800 or questions != 1 or answers or authority or additional:
            return b""
        offset = 12
        labels = []
        while offset < len(query):
            size = query[offset]
            offset += 1
            if size == 0:
                break
            if size > 63 or offset + size > len(query):
                return b""
            labels.append(query[offset : offset + size])
            offset += size
        else:
            return b""
        if offset + 4 != len(query) or offset - 12 > 255:
            return b""
        kind, dns_class = struct.unpack("!HH", query[offset:])
        name = b".".join(labels).lower()
        matches = name == self.hostname.encode("ascii") and kind == 1 and dns_class == 1
        response_flags = 0x8000 | (flags & 0x0100) | 0x0080 | (0 if matches else 3)
        header = struct.pack("!6H", ident, response_flags, 1, int(matches), 0, 0)
        if not matches:
            return header + query[12:]
        self._dns_answer_count += 1
        return header + query[12:] + struct.pack("!HHHIH4s", 0xC00C, 1, 1, 60, 4, b"\x0a\x00\x02\x64")

    def upgrade(self, request: bytes) -> bytes:
        if len(request) > _HTTP_LIMIT or not request.endswith(b"\r\n\r\n"):
            return _BAD_REQUEST
        lines = request[:-4].split(b"\r\n")
        if not lines or lines[0] != f"GET {self.path} HTTP/1.1".encode("ascii"):
            return _BAD_REQUEST
        headers: dict[bytes, bytes] = {}
        for line in lines[1:]:
            name, separator, value = line.partition(b":")
            if not separator or not _HEADER_NAME.fullmatch(name):
                return _BAD_REQUEST
            name = name.lower()
            if name in headers or any(c < 32 and c != 9 or c == 127 for c in value):
                return _BAD_REQUEST
            headers[name] = value.strip(b" \t")
        host = headers.get(b"host", b"")
        try:
            self._observed_host = host.decode("ascii")
            key = headers.get(b"sec-websocket-key", b"")
            decoded_key = base64.b64decode(key, validate=True)
        except (UnicodeDecodeError, binascii.Error, ValueError):
            return _BAD_REQUEST
        expected_hosts = {f"{self.hostname}:{self.port}"}
        if self.port == 80:
            expected_hosts.add(self.hostname)
        connection = {token.strip().lower() for token in headers.get(b"connection", b"").split(b",")}
        if (
            self._observed_host.lower() not in expected_hosts
            or headers.get(b"upgrade", b"").lower() != b"websocket"
            or b"upgrade" not in connection
            or headers.get(b"sec-websocket-version") != b"13"
            or len(decoded_key) != 16
            or base64.b64encode(decoded_key) != key
        ):
            return _BAD_REQUEST
        accept = base64.b64encode(hashlib.sha1(key + _GUID).digest())
        response = (
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n"
        )
        if self._upgrade_count == 0:
            size = len(self._message)
            length = bytes([size]) if size < 126 else b"\x7e" + struct.pack("!H", size)
            response += b"\x81" + length + self._message
        self._upgrade_count += 1
        return response + b"\x88\x00"

    def report(self) -> dict:
        return {
            "observed_host": self._observed_host,
            "upgrade_count": self._upgrade_count,
            "reconnect_count": max(0, self._upgrade_count - 1),
            "dns_count": self._dns_count,
            "dns_answer_count": self._dns_answer_count,
        }
