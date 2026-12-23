"""Shared sign of life of firmware workers: one lock file per ready worker process."""

import fcntl
import os
import uuid
from contextlib import suppress
from pathlib import Path

_DIRECTORY = "firmware-workers"
_ORIGINS = ("local", "hosted")
_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


def _origin(origin: str) -> str:
    if origin not in _ORIGINS:
        raise ValueError("invalid origin")
    return origin


def _locks(directory: Path, origin: str):
    """Lock files of one origin, as readers scan them."""
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return
    for name in names:
        if name.startswith(origin + ".") and name.endswith(".lock"):
            yield directory / name


def _pending(directory: Path):
    """Files of locks being created: readers never scan these, and they are removed only while unlocked."""
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return
    for name in names:
        if name.startswith(".") and name.endswith(".tmp"):
            yield directory / name


def _same_file(path: Path, descriptor: int) -> bool:
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return False
    current = os.fstat(descriptor)
    return (info.st_dev, info.st_ino) == (current.st_dev, current.st_ino)


def available(root: Path, origin: str) -> bool:
    """Return True while a live worker of this origin holds its lock; never waits."""
    directory = Path(root) / _DIRECTORY
    for path in _locks(directory, _origin(origin)):
        try:
            descriptor = os.open(path, _FLAGS)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(descriptor)
    return False


class Lease:
    """The lock of one worker process, held while the worker is ready and released when it is not."""

    def __init__(self, root: Path, origin: str):
        self._directory = Path(root) / _DIRECTORY
        self._origin = _origin(origin)
        self._descriptor = None
        self._path = None

    @property
    def held(self) -> bool:
        return self._descriptor is not None

    def hold(self) -> None:
        """Create the lock under a name readers do not scan, lock it, then publish it under its final name."""
        if self.held:
            return
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        while True:
            temporary = self._directory / f".{uuid.uuid4().hex}.tmp"
            descriptor = os.open(temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(descriptor)
                continue
            if _same_file(temporary, descriptor):
                break
            os.close(descriptor)
        path = self._directory / f"{self._origin}.{uuid.uuid4().hex}.lock"
        os.rename(temporary, path)
        self._descriptor, self._path = descriptor, path

    def release(self) -> None:
        if not self.held:
            return
        with suppress(FileNotFoundError):
            os.unlink(self._path)
        os.close(self._descriptor)
        self._descriptor = self._path = None

    def remove_stale(self) -> None:
        """Remove lock files of this origin, and leftovers of locks being created, that no live worker holds."""
        candidates = [*_locks(self._directory, self._origin), *_pending(self._directory)]
        for path in candidates:
            if path == self._path:
                continue
            try:
                descriptor = os.open(path, _FLAGS)
            except FileNotFoundError:
                continue
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if _same_file(path, descriptor):
                    with suppress(FileNotFoundError):
                        os.unlink(path)
            except BlockingIOError:
                continue
            finally:
                os.close(descriptor)
