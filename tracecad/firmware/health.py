"""Process liveness for the independent firmware worker."""

import contextlib
import fcntl
from pathlib import Path

MARKER = Path("/tmp/trace-firmware-worker.lock")


@contextlib.contextmanager
def running():
    with MARKER.open("a") as marker:
        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main() -> None:
    try:
        with MARKER.open("r") as marker:
            try:
                fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
    except OSError:
        pass
    raise SystemExit(1)


if __name__ == "__main__":
    main()
