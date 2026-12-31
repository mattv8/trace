import struct

import pytest

from tracecad.firmware.peer import Peer
from tracecad.firmware.virtual_lan import VirtualLan

MAC = bytes.fromhex("525400123456")
VMAC = bytes.fromhex("525400123402")
GUEST = bytes((10, 0, 2, 15))
GATEWAY = bytes((10, 0, 2, 2))
PEER = bytes((10, 0, 2, 100))


def ethernet(kind, payload, dst=VMAC):
    return dst + MAC + struct.pack("!H", kind) + payload


def ip(protocol, source, dest, payload):
    header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), 0, 0, 64, protocol, 0, source, dest)
    return ethernet(0x800, header + payload)


def udp(source, dest, payload):
    return struct.pack("!HHHH", source, dest, 8 + len(payload), 0) + payload


def tcp(seq, ack, flags, payload=b"", window=4096, port=12345):
    return struct.pack("!HHIIBBHHH", port, 80, seq, ack, 0x50, flags, window, 0, 0) + payload


def checksum(data):
    if len(data) % 2:
        data += b"\0"
    value = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while value >> 16:
        value = (value & 0xFFFF) + (value >> 16)
    return value


def assert_valid_checksums(frame):
    packet = frame[14:]
    assert checksum(packet[:20]) == 0xFFFF
    segment = packet[20:]
    pseudo = packet[12:20] + struct.pack("!BBH", 0, packet[9], len(segment))
    assert checksum(pseudo + segment) == 0xFFFF


def test_arp_only_known_addresses():
    lan = VirtualLan(Peer("peer.test", "hello", "/", 80))
    def request(target):
        return ethernet(0x806, struct.pack("!HHBBH6s4s6s4s", 1, 0x800, 6, 4, 1, MAC, GUEST, b"\0" * 6, target), b"\xff" * 6)
    assert lan.receive(request(GATEWAY))[0][28:32] == GATEWAY
    assert lan.receive(request(PEER))[0][28:32] == PEER
    assert lan.receive(request(bytes((8, 8, 8, 8)))) == []
    assert lan.receive(b"x" * 1601) == []


def test_dhcp_and_dns():
    lan = VirtualLan(Peer("peer.test", "hello", "/", 80))
    bootp = struct.pack("!BBBBIHH4s4s4s4s16s64s128s", 1, 1, 6, 0, 42, 0, 0, b"\0"*4, b"\0"*4, b"\0"*4, b"\0"*4, MAC, b"", b"")
    for kind, expected in ((1, 2), (3, 5)):
        request = bootp + b"\x63\x82\x53\x63\x35\x01" + bytes([kind]) + b"\xff"
        response = lan.receive(ip(17, b"\0"*4, b"\xff"*4, udp(68, 67, request)))[0]
        assert_valid_checksums(response)
        assert response[42 + 16:42 + 20] == GUEST
        assert b"\x35\x01" + bytes([expected]) in response
    query = struct.pack("!6H", 1, 0x100, 1, 0, 0, 0) + b"\x04peer\x04test\0\0\x01\0\x01"
    response = lan.receive(ip(17, GUEST, GATEWAY, udp(1234, 53, query)))[0]
    assert_valid_checksums(response)
    assert response.endswith(PEER)
    assert lan.receive(ip(17, GUEST, bytes((8, 8, 8, 8)), udp(1234, 53, query))) == []


def test_tcp_upgrade_reconnect_and_limits():
    peer = Peer("peer.test", "hello", "/", 80)
    lan = VirtualLan(peer)
    request = (b"GET / HTTP/1.1\r\nHost: peer.test\r\nUpgrade: websocket\r\n"
               b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
               b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
    for port in (12345, 12346):
        syn = lan.receive(ip(6, GUEST, PEER, tcp(100, 0, 2, port=port)))[0]
        assert_valid_checksums(syn)
        server_seq = struct.unpack("!I", syn[38:42])[0]
        assert syn[47] == 0x12
        assert lan.receive(ip(6, GUEST, PEER, tcp(101, server_seq + 1, 0x10, port=port))) == []
        response = lan.receive(ip(6, GUEST, PEER, tcp(101, server_seq + 1, 0x18, request, port=port)))[0]
        assert_valid_checksums(response)
        assert response[47] == 0x19
        assert b"HTTP/1.1 101" in response
    assert peer.report()["reconnect_count"] == 1
    assert lan.receive(ip(6, GUEST, PEER, tcp(100, 0, 2, window=511))) == []


def test_partial_requests_and_bad_packets():
    peer = Peer("peer.test", "hello", "/", 80)
    lan = VirtualLan(peer)
    syn = lan.receive(ip(6, GUEST, PEER, tcp(100, 0, 2)))[0]
    ack = struct.unpack("!I", syn[38:42])[0] + 1
    first = b"GET / HTTP/1.1\r\n"
    partial = lan.receive(ip(6, GUEST, PEER, tcp(101, ack, 0x18, first)))[0]
    assert partial[47] == 0x10
    assert lan.receive(ip(6, GUEST, PEER, tcp(101, ack, 0x18, first))) == []
    tail = b"Host: peer.test\r\n\r\n"
    result = lan.receive(ip(6, GUEST, PEER, tcp(101 + len(first), ack, 0x18, tail)))[0]
    assert b"HTTP/1.1 400" in result
    fragmented = bytearray(ip(17, GUEST, GATEWAY, udp(1, 53, b"abc")))
    fragmented[20:22] = b"\x20\x00"
    assert lan.receive(bytes(fragmented)) == []
    assert lan.receive(ip(17, GUEST, GATEWAY, b"\0" * 7)) == []


def test_oversized_request_is_discarded():
    peer = Peer("peer.test", "hello", "/", 80)
    lan = VirtualLan(peer)
    syn = lan.receive(ip(6, GUEST, PEER, tcp(100, 0, 2)))[0]
    ack = struct.unpack("!I", syn[38:42])[0] + 1
    seq = 101
    for _ in range(8):
        chunk = b"x" * 1024
        assert lan.receive(ip(6, GUEST, PEER, tcp(seq, ack, 0x18, chunk)))
        seq += len(chunk)
    assert lan.receive(ip(6, GUEST, PEER, tcp(seq, ack, 0x18, b"x"))) == []
    assert peer.report()["upgrade_count"] == 0
    assert lan.receive(ip(6, GUEST, PEER, tcp(200, 0, 2)))


def test_repeated_syn_resends_same_syn_ack_without_losing_partial_request():
    lan = VirtualLan(Peer("peer.test", "hello", "/", 80))
    syn = ip(6, GUEST, PEER, tcp(100, 0, 2))
    first = lan.receive(syn)
    assert lan.receive(syn) == first
    ack = struct.unpack("!I", first[0][38:42])[0] + 1
    partial = b"GET / HTTP/1.1\r\n"
    assert lan.receive(ip(6, GUEST, PEER, tcp(101, ack, 0x18, partial)))
    assert lan.receive(syn) == []
    reply = lan.receive(ip(6, GUEST, PEER, tcp(101 + len(partial), ack, 0x18, b"Host: peer.test\r\n\r\n")))
    assert b"HTTP/1.1 400" in reply[0]


def test_new_port_syn_replaces_half_open_connection():
    lan = VirtualLan(Peer("peer.test", "hello", "/", 80))
    first = lan.receive(ip(6, GUEST, PEER, tcp(100, 0, 2)))[0]
    ack, seq = struct.unpack("!II", first[38:46])
    response = lan.receive(ip(6, GUEST, PEER, tcp(200, 0, 2, port=12346)))
    assert len(response) == 1
    assert response[0][47] == 0x12
    assert struct.unpack("!I", response[0][42:46])[0] == 201
    assert lan.receive(ip(6, GUEST, PEER, tcp(seq, ack + 1, 0x18, b"old"))) == []


def test_unrelated_or_out_of_order_close_does_not_release_connection():
    lan = VirtualLan(Peer("peer.test", "hello", "/", 80))
    syn = ip(6, GUEST, PEER, tcp(100, 0, 2))
    first = lan.receive(syn)
    ack, seq = struct.unpack("!II", first[0][38:46])
    assert lan.receive(ip(6, GUEST, PEER, tcp(seq, ack + 1, 0x14, port=12346))) == []
    assert lan.receive(ip(6, GUEST, PEER, tcp(seq + 1, ack + 1, 0x11))) == []
    assert lan.receive(syn) == first


@pytest.mark.parametrize("flags", [0x01, 0x11, 0x04, 0x14])
def test_premature_close_releases_connection(flags):
    lan = VirtualLan(Peer("peer.test", "hello", "/", 80))
    syn_ack = lan.receive(ip(6, GUEST, PEER, tcp(100, 0, 2)))[0]
    ack, seq = struct.unpack("!II", syn_ack[38:46])
    lan.receive(ip(6, GUEST, PEER, tcp(seq, ack + 1, flags, window=0)))
    assert lan.receive(ip(6, GUEST, PEER, tcp(200, 0, 2)))
