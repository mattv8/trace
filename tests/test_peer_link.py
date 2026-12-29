import os
import socket
import struct
from types import SimpleNamespace

import pytest

from tests.test_virtual_lan import GUEST, PEER, ip, tcp
from tracecad.firmware import emulator_service, execution
from tracecad.firmware.network_link import Link, make_peer


def request(peer, **flags):
    return {
        "schema": emulator_service.SCHEMA,
        "run": "a" * 32,
        "emulator": emulator_service.EMULATOR,
        "chip": emulator_service.CHIP,
        "params": {"end_ns": 100, "peer": peer, **flags},
    }


def test_peer_request_is_accepted():
    peer = {"hostname": "device.test", "path": "/", "message": "hello"}
    assert emulator_service._request(request(peer)).peer == peer


@pytest.mark.parametrize("peer", [
    None, {}, {"hostname": "device.test", "path": "/", "message": "é"},
    {"hostname": "device.test", "path": "/", "message": "", "port": 80},
    {"hostname": "device.test", "path": "/", "message": "x" * 257},
])
def test_invalid_peer_is_refused(peer):
    with pytest.raises(emulator_service.ProtocolError):
        emulator_service._request(request(peer))


@pytest.mark.parametrize("flag", ["realtime", "allowance"])
def test_peer_is_incompatible_with_other_run_modes(flag):
    peer = {"hostname": "device.test", "path": "/", "message": "hello"}
    with pytest.raises(emulator_service.ProtocolError):
        emulator_service._request(request(peer, **{flag: True}))


def test_socket_exchange_records_tap_after_message(tmp_path):
    (tmp_path / "tap.txt").write_bytes(b"earlier\n")
    folder = emulator_service._Folder(os.open(tmp_path, os.O_RDONLY))
    guest, host = socket.socketpair()
    try:
        link = Link(host, make_peer({"hostname": "peer.test", "path": "/", "message": "hello"}))
        syn = ip(6, GUEST, PEER, tcp(100, 0, 2))
        wire = struct.pack("!I", len(syn)) + syn
        guest.sendall(wire[:3])
        link.service(folder)
        guest.sendall(wire[3:])
        link.service(folder)
        response = guest.recv(4096)
        assert struct.unpack("!I", response[:4])[0] == len(response) - 4
        payload = (b"GET / HTTP/1.1\r\nHost: peer.test\r\nUpgrade: websocket\r\n"
                   b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                   b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
        frame = ip(6, GUEST, PEER, tcp(101, 2, 0x18, payload))
        guest.sendall(struct.pack("!I", len(frame)) + frame)
        link.service(folder)
        assert b"HTTP/1.1 101" in guest.recv(4096)
        assert link.report()["message_tap_bytes"] == len(b"earlier\n")
        assert link.report()["upgrade_count"] == 1
    finally:
        guest.close()
        host.close()
        folder.close()


@pytest.mark.parametrize("length", [0, 13, 1601, 0xFFFFFFFF])
def test_socket_rejects_invalid_frame_length(length, tmp_path):
    guest, host = socket.socketpair()
    folder = emulator_service._Folder(os.open(tmp_path, os.O_RDONLY))
    try:
        link = Link(host, make_peer({"hostname": "peer.test", "path": "/", "message": ""}))
        guest.sendall(struct.pack("!I", length))
        with pytest.raises(ValueError):
            link.service(folder)
    finally:
        guest.close()
        host.close()
        folder.close()


def test_start_passes_only_an_anonymous_peer_socket(monkeypatch, tmp_path):
    service = object.__new__(emulator_service.Service)
    service.volume = tmp_path
    service.binary = tmp_path / "qemu"
    captured = {}

    def start(arguments, **kwargs):
        captured.update(arguments=arguments, kwargs=kwargs)
        os.fstat(kwargs["pass_fds"][0])
        return SimpleNamespace()

    monkeypatch.setattr(emulator_service.subprocess, "Popen", start)
    peer = {"hostname": "peer.test", "path": "/", "message": "secret"}
    process, stderr = service._start(emulator_service._request(request(peer)))
    try:
        arguments, kwargs = captured["arguments"], captured["kwargs"]
        descriptor = kwargs["pass_fds"][0]
        assert arguments[arguments.index("-nic") + 1] == f"socket,model=esp32_wifi,fd={descriptor}"
        assert arguments[arguments.index("-icount") + 1] == "shift=3,align=off,sleep=on"
        assert "secret" not in " ".join(arguments)
        with pytest.raises(OSError):
            os.fstat(descriptor)
        assert process.peer_socket.family == socket.AF_UNIX
    finally:
        process.peer_socket.close()
        stderr.close()


def test_legacy_start_keeps_unpaced_no_network_arguments(monkeypatch, tmp_path):
    service = object.__new__(emulator_service.Service)
    service.volume = tmp_path
    service.binary = tmp_path / "qemu"
    captured = {}

    def start(arguments, **kwargs):
        captured.update(arguments=arguments, kwargs=kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(emulator_service.subprocess, "Popen", start)
    message = request({"hostname": "peer.test", "path": "/", "message": ""})
    del message["params"]["peer"]
    _, stderr = service._start(emulator_service._request(message))
    try:
        arguments = captured["arguments"]
        assert arguments[arguments.index("-nic") + 1] == "none"
        assert arguments[arguments.index("-icount") + 1] == "shift=3,align=off,sleep=off"
        assert "pass_fds" not in captured["kwargs"]
    finally:
        stderr.close()


def test_upgrade_handoff_waits_for_final_byte(tmp_path):
    tap = tmp_path / "tap.txt"
    tap.write_bytes(b"before")
    folder = emulator_service._Folder(os.open(tmp_path, os.O_RDONLY))
    guest, host = socket.socketpair()

    class Backpressure:
        limit = None
        gpio = b""

        def setblocking(self, value):
            host.setblocking(value)

        def recv(self, size):
            return host.recv(size)

        def send(self, data):
            if self.limit == 0:
                raise BlockingIOError
            sent = host.send(data[:self.limit])
            if self.gpio:
                with tap.open("ab") as target:
                    target.write(self.gpio)
            return sent

    try:
        sock = Backpressure()
        link = Link(sock, make_peer({"hostname": "peer.test", "path": "/", "message": "hello"}))
        syn = ip(6, GUEST, PEER, tcp(100, 0, 2))
        guest.sendall(struct.pack("!I", len(syn)) + syn)
        link.service(folder)
        guest.recv(4096)
        payload = (b"GET / HTTP/1.1\r\nHost: peer.test\r\nUpgrade: websocket\r\n"
                   b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                   b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
        frame = ip(6, GUEST, PEER, tcp(101, 2, 0x18, payload))
        sock.limit = 0
        guest.sendall(struct.pack("!I", len(frame)) + frame)
        link.service(folder)
        assert link.report()["message_tap_bytes"] is None
        tap.write_bytes(b"before and during")
        sock.limit = 1
        link.service(folder)
        assert link.report()["message_tap_bytes"] is None
        tap.write_bytes(b"before and during and after")
        sock.limit = None
        sock.gpio = b"\ngpio 4 1\n"
        link.service(folder)
        assert tap.read_bytes()[link.report()["message_tap_bytes"]:] == sock.gpio
        assert link.report()["handoff_end_bytes"] == len(tap.read_bytes())
    finally:
        guest.close()
        host.close()
        folder.close()


def test_guest_eof_is_not_a_network_error(tmp_path):
    folder = emulator_service._Folder(os.open(tmp_path, os.O_RDONLY))
    guest, host = socket.socketpair()
    try:
        link = Link(host, make_peer({"hostname": "peer.test", "path": "/", "message": ""}))
        guest.close()
        link.service(folder)
        assert link.closed
    finally:
        guest.close()
        host.close()
        folder.close()


@pytest.mark.parametrize("ended", ["complete", "exited"])
def test_backend_accepts_undelivered_upgrade_only_on_complete(monkeypatch, ended):
    backend = object.__new__(execution.ServiceBackend)
    backend._lock = None
    stage = SimpleNamespace(publish=lambda: None)
    backend._stage_type = type(stage)
    monkeypatch.setattr(backend, "own_digest", lambda: "a" * 64)
    monkeypatch.setattr(backend, "_mark", lambda: None)
    monkeypatch.setattr(backend, "_accepted", lambda *args: bytearray())
    monkeypatch.setattr(backend, "_settle", lambda *args: None)
    monkeypatch.setattr(backend, "_check_clean", lambda: None)
    monkeypatch.setattr(execution, "_is_regular", lambda *args: True)
    observations = {"observed_host": "peer.test", "upgrade_count": 1, "reconnect_count": 0,
                    "dns_count": 0, "dns_answer_count": 0, "message_tap_bytes": None, "handoff_end_bytes": None}
    monkeypatch.setattr(execution, "_service_run", lambda *args: {"exit": 0, "ended": ended, "observations": observations})
    peer = {"hostname": "peer.test", "path": "/", "message": "hello"}
    if ended == "complete":
        backend.execute("a" * 32, stage, 100, list, peer=peer)
        assert peer["observations"] == observations
    else:
        with pytest.raises(ValueError):
            backend.execute("a" * 32, stage, 100, list, peer=peer)
        assert "observations" not in peer
