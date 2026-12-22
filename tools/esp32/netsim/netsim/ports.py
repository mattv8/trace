import socket

BROKER_PORTS = (8883, 5369, 4369, 4370, 18083, 18084, 1883, 8083, 8084)


def broker_ports() -> dict[int, bool]:
    result = {}
    for port in BROKER_PORTS:
        try:
            with socket.create_connection(("broker.netsim.test", port), timeout=1):
                result[port] = True
        except (ConnectionRefusedError, TimeoutError):
            result[port] = False
    return result
