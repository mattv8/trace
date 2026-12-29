import base64
import struct

import pytest

from tracecad.firmware.peer import Peer


def query(name="peer.test", kind=1):
    labels = b"".join(bytes([len(part)]) + part.encode() for part in name.split("."))
    return struct.pack("!HHHHHH", 42, 0x100, 1, 0, 0, 0) + labels + b"\0" + struct.pack("!HH", kind, 1)


def request(host="peer.test:8080", path="/ws", key="dGhlIHNhbXBsZSBub25jZQ=="):
    return (
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
        f"Connection: keep-alive, Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode()


def test_dns_answers_only_matching_a():
    peer = Peer("peer.test", "hello", "/ws", 8080)
    answer = peer.dns(query())
    assert struct.unpack("!H", answer[6:8])[0] == 1
    assert answer.endswith(b"\x0a\x00\x02\x64")
    assert peer.dns(query("other.test"))[3] & 15 == 3
    assert peer.dns(query(kind=28))[3] & 15 != 0
    assert peer.dns(b"bad") == b""
    assert peer.dns(query() + b"x" * 1024) == b""


def test_websocket_handshake_message_and_reconnection():
    peer = Peer("peer.test", "hé", "/ws", 8080)
    response = peer.upgrade(request())
    headers, frames = response.split(b"\r\n\r\n", 1)
    assert headers.startswith(b"HTTP/1.1 101 ")
    assert b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in headers
    assert frames == b"\x81\x03h\xc3\xa9\x88\x00"
    assert peer.upgrade(request()).endswith(b"\r\n\r\n\x88\x00")
    report = peer.report()
    assert report["upgrade_count"] == 2
    assert report["reconnect_count"] == 1
    assert report["observed_host"] == "peer.test:8080"


def test_long_frame_and_default_http_port():
    peer = Peer("peer.test", "a" * 126, "/", 80)
    result = peer.upgrade(request(host="peer.test", path="/"))
    assert result.endswith(b"\x81\x7e\x00\x7e" + b"a" * 126 + b"\x88\x00")


@pytest.mark.parametrize("host", ["peer.test", "peer.test:80", "PEER.TEST:80"])
def test_default_http_port_accepts_exact_authority(host):
    peer = Peer("peer.test", "", "/", 80)
    assert peer.upgrade(request(host=host, path="/")).startswith(b"HTTP/1.1 101 ")


@pytest.mark.parametrize("host", ["peer.test:080", "peer.test:81", "other.test:80"])
def test_default_http_port_rejects_other_authorities(host):
    peer = Peer("peer.test", "", "/", 80)
    assert peer.upgrade(request(host=host, path="/")).startswith(b"HTTP/1.1 400 ")


def test_dns_report_and_malformed_packets():
    peer = Peer("peer.test", "", "/", 80)
    peer.dns(query())
    peer.dns(query("other.test"))
    assert peer.dns(query()[:13] + b"\xc0\x0c" + query()[-4:]) == b""
    assert peer.report()["dns_count"] == 3
    assert peer.report()["dns_answer_count"] == 1


@pytest.mark.parametrize("bad", [
    request(host="other.test:8080"),
    request(host="peer.test"),
    request(path="/wrong"),
    request(key=base64.b64encode(b"short").decode()),
    request().replace(b"Version: 13", b"Version: 12"),
    request() + b"x" * 9000,
    request().replace(b"Host: peer.test:8080\r\n", b"Host: peer.test:8080\r\nHost: evil\r\n"),
])
def test_invalid_handshakes_do_not_upgrade(bad):
    peer = Peer("peer.test", "hello", "/ws", 8080)
    assert not peer.upgrade(bad).startswith(b"HTTP/1.1 101 ")
    assert peer.report()["upgrade_count"] == 0
