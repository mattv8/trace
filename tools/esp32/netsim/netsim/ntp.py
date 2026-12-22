import socket
import struct
import time

NTP_EPOCH = 2_208_988_800


def reply(request: bytes, now: float) -> bytes | None:
    if len(request) < 48 or request[0] & 7 != 3 or (request[0] >> 3) & 7 not in (3, 4):
        return None
    seconds = int(now)
    timestamp = struct.pack("!II", (seconds + NTP_EPOCH) & 0xFFFFFFFF, int((now - seconds) * 2**32))
    response = bytearray(48)
    response[0] = (request[0] & 0x38) | 4
    response[1] = 1
    response[2] = request[2]
    response[3] = 0xEC
    response[12:16] = b"LOCL"
    response[16:24] = timestamp
    response[24:32] = request[40:48]
    response[32:40] = timestamp
    response[40:48] = timestamp
    return bytes(response)


def serve(host: str = "0.0.0.0", port: int = 123, *, silent: bool = False, clock=time.time) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind((host, port))
        while True:
            request, address = server.recvfrom(65535)
            response = None if silent else reply(request, clock())
            if response is not None:
                server.sendto(response, address)
