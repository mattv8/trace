import multiprocessing
import socket
import struct

import pytest
from netsim import ntp


def fixed_clock():
    return 1000.5


def serve_with_ready(port, silent, ready, received):
    original = socket.socket

    class ReadySocket(original):
        def bind(self, address):
            super().bind(address)
            ready.set()

        def recvfrom(self, size):
            packet = super().recvfrom(size)
            received.set()
            return packet

    ntp.socket.socket = ReadySocket
    ntp.serve("127.0.0.1", port, silent=silent, clock=fixed_clock)


def test_reply_fields():
    request = bytearray(48)
    request[0] = 0x23
    request[40:48] = b"12345678"
    response = ntp.reply(bytes(request), 1000.5)
    assert response[0] == 0x24
    assert response[1] == 1
    assert response[24:32] == b"12345678"
    expected = struct.pack("!II", 2208989800, 2**31)
    assert response[32:40] == response[40:48] == expected
    request[0] = 0x1b
    response = ntp.reply(bytes(request), 1000.5)
    assert response[0] == 0x1c
    assert response[1] == 1


@pytest.mark.parametrize("packet", [b"", bytes(47), bytes(48), b"\x24" + bytes(47)])
def test_bad_request(packet):
    assert ntp.reply(packet, 1000) is None


@pytest.mark.parametrize("silent", [False, True])
def test_udp_round_trip(silent):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    ready = multiprocessing.Event()
    received = multiprocessing.Event()
    server = multiprocessing.Process(target=serve_with_ready, args=(port, silent, ready, received))
    server.start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(0.15)
            request = b"\x23" + bytes(47)
            assert ready.wait(2), "NTP server did not bind"
            client.sendto(request, ("127.0.0.1", port))
            assert received.wait(2), "NTP server did not receive request"
            if silent:
                with pytest.raises(TimeoutError):
                    client.recvfrom(512)
                assert server.is_alive()
            else:
                assert client.recvfrom(512)[0] == ntp.reply(request, fixed_clock())
    finally:
        server.terminate()
        server.join(2)
