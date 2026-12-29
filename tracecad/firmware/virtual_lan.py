"""A small, isolated Ethernet peer for one emulated client."""

import struct

from tracecad.firmware.peer import Peer

_MAC = bytes.fromhex("525400123402")
_GUEST = b"\x0a\x00\x02\x0f"
_GATEWAY = b"\x0a\x00\x02\x02"
_PEER = b"\x0a\x00\x02\x64"
_BROADCAST = b"\xff" * 6
_ANY = b"\0" * 4
_MAX_FRAME = 1600
_MAX_REQUEST = 8192


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    value = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while value >> 16:
        value = (value & 0xFFFF) + (value >> 16)
    return (~value) & 0xFFFF


def _ip_packet(mac: bytes, source: bytes, dest: bytes, protocol: int, payload: bytes) -> bytes:
    header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), 0, 0, 64, protocol, 0, source, dest)
    checksum = _checksum(header)
    header = header[:10] + struct.pack("!H", checksum) + header[12:]
    return mac + _MAC + b"\x08\x00" + header + payload


def _transport_checksum(source: bytes, dest: bytes, protocol: int, segment: bytes) -> int:
    pseudo = source + dest + struct.pack("!BBH", 0, protocol, len(segment))
    return _checksum(pseudo + segment)


def _valid_tcp_options(options: bytes) -> bool:
    offset = 0
    while offset < len(options):
        kind = options[offset]
        if kind == 0:
            return not any(options[offset + 1:])
        if kind == 1:
            offset += 1
            continue
        if offset + 1 >= len(options) or options[offset + 1] < 2:
            return False
        offset += options[offset + 1]
        if offset > len(options):
            return False
    return True


def _udp(mac: bytes, source: bytes, dest: bytes, sport: int, dport: int, payload: bytes) -> bytes:
    segment = struct.pack("!HHHH", sport, dport, 8 + len(payload), 0) + payload
    checksum = _transport_checksum(source, dest, 17, segment) or 0xFFFF
    segment = segment[:6] + struct.pack("!H", checksum) + segment[8:]
    return _ip_packet(mac, source, dest, 17, segment)


class VirtualLan:
    """Process bounded Ethernet frames without host networking or forwarding."""

    def __init__(self, peer: Peer):
        self.peer = peer
        self._connection: dict | None = None

    def receive(self, frame: bytes) -> list[bytes]:
        if len(frame) < 14 or len(frame) > _MAX_FRAME or frame[:6] not in (_MAC, _BROADCAST):
            return []
        mac, kind, payload = frame[6:12], frame[12:14], frame[14:]
        if kind == b"\x08\x06":
            return self._arp(mac, payload)
        if kind != b"\x08\x00" or len(payload) < 20 or payload[0] != 0x45:
            return []
        length, fragment = struct.unpack("!HH", payload[2:4] + payload[6:8])
        if length < 20 or length > len(payload) or fragment & 0xBFFF:
            return []
        source, dest, protocol = payload[12:16], payload[16:20], payload[9]
        body = payload[20:length]
        if protocol == 17:
            return self._receive_udp(mac, source, dest, body)
        if protocol == 6 and source == _GUEST and dest == _PEER:
            return self._receive_tcp(mac, body)
        return []

    def _arp(self, mac: bytes, packet: bytes) -> list[bytes]:
        if len(packet) < 28:
            return []
        hardware, protocol, hlen, plen, operation, sender, sender_ip, _, target = struct.unpack(
            "!HHBBH6s4s6s4s", packet[:28]
        )
        if (hardware, protocol, hlen, plen, operation) != (1, 0x800, 6, 4, 1):
            return []
        if sender != mac or target not in (_GATEWAY, _PEER):
            return []
        reply = struct.pack("!HHBBH6s4s6s4s", 1, 0x800, 6, 4, 2, _MAC, target, mac, sender_ip)
        return [mac + _MAC + b"\x08\x06" + reply]

    def _receive_udp(self, mac: bytes, source: bytes, dest: bytes, packet: bytes) -> list[bytes]:
        if len(packet) < 8:
            return []
        sport, dport, length, _ = struct.unpack("!HHHH", packet[:8])
        if length != len(packet) or length < 8:
            return []
        payload = packet[8:]
        if (sport, dport) == (68, 67) and source in (_ANY, _GUEST) and dest in (_GATEWAY, b"\xff" * 4):
            reply = self._dhcp(mac, payload)
            return [_udp(_BROADCAST, _GATEWAY, b"\xff" * 4, 67, 68, reply)] if reply else []
        if source == _GUEST and dest == _GATEWAY and dport == 53:
            reply = self.peer.dns(payload)
            return [_udp(mac, _GATEWAY, _GUEST, 53, sport, reply)] if reply else []
        return []

    def _dhcp(self, mac: bytes, packet: bytes) -> bytes:
        if len(packet) < 240 or packet[:3] != b"\x01\x01\x06" or packet[28:34] != mac:
            return b""
        if packet[236:240] != b"\x63\x82\x53\x63":
            return b""
        offset, message = 240, None
        while offset < len(packet):
            code = packet[offset]
            offset += 1
            if code == 255:
                break
            if code == 0:
                continue
            if offset >= len(packet):
                return b""
            size = packet[offset]
            offset += 1
            if offset + size > len(packet):
                return b""
            if code == 53:
                if size != 1 or message is not None:
                    return b""
                message = packet[offset]
            offset += size
        else:
            return b""
        if message not in (1, 3):
            return b""
        reply = bytearray(240)
        reply[:4] = b"\x02\x01\x06\0"
        reply[4:8] = packet[4:8]
        reply[10:12] = packet[10:12]
        reply[16:20], reply[20:24], reply[28:34] = _GUEST, _GATEWAY, mac
        reply[236:240] = b"\x63\x82\x53\x63"
        reply.extend(b"\x35\x01" + bytes([2 if message == 1 else 5]))
        reply.extend(b"\x36\x04" + _GATEWAY + b"\x01\x04\xff\xff\xff\x00")
        reply.extend(b"\x03\x04" + _GATEWAY + b"\x06\x04" + _GATEWAY)
        reply.extend(b"\x33\x04" + struct.pack("!I", 3600) + b"\xff")
        return bytes(reply)

    def _tcp_reply(self, connection: dict, flags: int, payload: bytes = b"") -> bytes:
        segment = struct.pack(
            "!HHIIBBHHH", 80, connection["port"], connection["server_seq"],
            connection["next_seq"], 0x50, flags, 8192, 0, 0,
        ) + payload
        checksum = _transport_checksum(_PEER, _GUEST, 6, segment)
        segment = segment[:16] + struct.pack("!H", checksum) + segment[18:]
        return _ip_packet(connection["mac"], _PEER, _GUEST, 6, segment)

    def _receive_tcp(self, mac: bytes, packet: bytes) -> list[bytes]:
        if len(packet) < 20:
            return []
        sport, dport, seq, ack, offset, flags, window, _, _ = struct.unpack("!HHIIBBHHH", packet[:20])
        header_len = (offset >> 4) * 4
        if dport != self.peer.port or dport != 80 or header_len < 20 or header_len > len(packet):
            return []
        if offset & 0x0F or not _valid_tcp_options(packet[20:header_len]):
            return []
        data = packet[header_len:]
        connection = self._connection
        if flags in (0x01, 0x11, 0x04, 0x14):
            if (connection is not None and (mac, sport) == (connection["mac"], connection["port"])
                    and seq == connection["next_seq"]
                    and (not flags & 0x10 or ack == connection["server_seq"]) and not data):
                self._connection = None
            return []
        if window < 512:
            return []
        if flags == 2 and not data:
            if connection is not None:
                if mac != connection["mac"]:
                    return []
                if sport == connection["port"]:
                    if connection["pending"] and seq == connection["syn_seq"]:
                        return [self._tcp_reply({**connection, "server_seq": 1}, 0x12)]
                    return []
            self._connection = {
                "mac": mac, "port": sport, "next_seq": (seq + 1) & 0xFFFFFFFF,
                "server_seq": 1, "request": b"", "syn_seq": seq, "pending": True,
            }
            reply = self._tcp_reply(self._connection, 0x12)
            self._connection["server_seq"] = 2
            return [reply]
        connection = self._connection
        if connection is None or (mac, sport) != (connection["mac"], connection["port"]):
            return []
        if flags not in (0x10, 0x18) or ack != connection["server_seq"] or seq != connection["next_seq"]:
            return []
        connection["pending"] = False
        if not data:
            return []
        request = connection["request"] + data
        if len(request) > _MAX_REQUEST:
            self._connection = None
            return []
        connection["request"] = request
        connection["next_seq"] = (seq + len(data)) & 0xFFFFFFFF
        if not request.endswith(b"\r\n\r\n"):
            return [self._tcp_reply(connection, 0x10)]
        response = self.peer.upgrade(request)
        self._connection = None
        if len(response) > 512:
            return []
        return [self._tcp_reply(connection, 0x19, response)]
