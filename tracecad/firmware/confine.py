"""A system call filter for the programs that run firmware: no sockets, and no way into another process.

Only Linux on x86_64 and arm64 has it. Importing works everywhere and needs only the standard library.
"""

import ctypes
import errno
import os
import platform
import socket
import sys
from collections.abc import Mapping
from dataclasses import dataclass

_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_SET_MODE_FILTER = 1
_SECCOMP_FILTER_FLAG_SPEC_ALLOW = 4
_LOAD_WORD, _JUMP_IF_EQUAL, _JUMP_IF_AT_LEAST, _RETURN = 0x20, 0x15, 0x35, 0x06
_CALL_OFFSET, _ARCHITECTURE_OFFSET = 0, 4
_ALLOW, _REFUSE, _END_PROCESS = 0x7FFF0000, 0x00050000 | errno.EPERM, 0x80000000
_FIRST_X32_CALL = 0x40000000


class Unconfined(OSError):
    """The filter could not be set."""


@dataclass(frozen=True)
class _Machine:
    architecture: int
    seccomp: int
    refused: Mapping[str, int]
    has_x32: bool = False


_MACHINES = {
    "x86_64": _Machine(architecture=0xC000003E, seccomp=317, has_x32=True, refused={
        "socket": 41, "socketpair": 53, "ptrace": 101, "process_vm_readv": 310, "process_vm_writev": 311,
        "io_uring_setup": 425, "pidfd_getfd": 438}),
    "aarch64": _Machine(architecture=0xC00000B7, seccomp=277, refused={
        "socket": 198, "socketpair": 199, "ptrace": 117, "process_vm_readv": 270, "process_vm_writev": 271,
        "io_uring_setup": 425, "pidfd_getfd": 438}),
}


class _Instruction(ctypes.Structure):
    """One step of the filter. A jump skips `if_true` or `if_false` of the steps that follow it."""

    _fields_ = [("code", ctypes.c_uint16), ("if_true", ctypes.c_uint8), ("if_false", ctypes.c_uint8),
                ("value", ctypes.c_uint32)]


class _Program(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint16), ("instructions", ctypes.POINTER(_Instruction))]


def _instructions(machine: _Machine) -> list[_Instruction]:
    """End the process on a call of another architecture, refuse the listed calls and allow the rest."""
    refuse = _Instruction(_RETURN, 0, 0, _REFUSE)
    steps = [
        _Instruction(_LOAD_WORD, 0, 0, _ARCHITECTURE_OFFSET),
        _Instruction(_JUMP_IF_EQUAL, 1, 0, machine.architecture),
        _Instruction(_RETURN, 0, 0, _END_PROCESS),
        _Instruction(_LOAD_WORD, 0, 0, _CALL_OFFSET),
    ]
    if machine.has_x32:
        steps += [_Instruction(_JUMP_IF_AT_LEAST, 0, 1, _FIRST_X32_CALL), refuse]
    for number in machine.refused.values():
        steps += [_Instruction(_JUMP_IF_EQUAL, 0, 1, number), refuse]
    return [*steps, _Instruction(_RETURN, 0, 0, _ALLOW)]


def _program(machine: _Machine) -> _Program:
    steps = _instructions(machine)
    return _Program(len(steps), (_Instruction * len(steps))(*steps))


# Prepared here, because `confine` runs between fork and exec.
_MACHINE = _MACHINES.get(platform.machine()) if sys.platform == "linux" else None
_PROGRAM = _program(_MACHINE) if _MACHINE else None
_LIBC = ctypes.CDLL(None, use_errno=True) if _MACHINE else None


def confine() -> None:
    """Filter the calls of this process and its children for good. For a child before exec; raises Unconfined."""
    if _MACHINE is None:
        raise Unconfined(errno.ENOSYS, "no system call filter on this computer")
    if _LIBC.prctl(_PR_SET_NO_NEW_PRIVS, *map(ctypes.c_ulong, (1, 0, 0, 0))) != 0:
        raise _unconfined()
    if _set_filter(_SECCOMP_FILTER_FLAG_SPEC_ALLOW):
        return
    # A kernel that does not know the flag may still have the filter.
    if ctypes.get_errno() != errno.EINVAL or not _set_filter(0):
        raise _unconfined()


def _set_filter(flags: int) -> bool:
    return _LIBC.syscall(ctypes.c_long(_MACHINE.seccomp), ctypes.c_uint(_SECCOMP_SET_MODE_FILTER), ctypes.c_uint(flags),
                         ctypes.byref(_PROGRAM)) == 0


def _unconfined() -> Unconfined:
    code = ctypes.get_errno()
    return Unconfined(code, os.strerror(code))


def is_possible() -> bool:
    """Whether a child can be confined here. A child tries it, so this process stays as it is."""
    if _MACHINE is None:
        return False
    child = os.fork()
    if child == 0:
        try:
            confine()
            os._exit(0 if _is_refused_a_socket() else 1)
        finally:  # Whatever happens, the child must not return into the code of its parent.
            os._exit(1)
    return os.waitpid(child, 0)[1] == 0


def _is_refused_a_socket() -> bool:
    try:
        socket.socket(socket.AF_UNIX).close()
    except PermissionError:
        return True
    return False
