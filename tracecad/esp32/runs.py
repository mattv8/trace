"""Run directories: every launch's private directories are created under one root that the container engine shares.

The root is a directory under the user's home, which the Colima engine on this machine shares with its virtual machine.
The system's temporary directory is not shared, and a bind source the engine cannot see makes the launch fail.
TRACE_ESP32_RUNS names another directory, which must be one the engine can see.
"""

import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

RUNS_ROOT = Path.home() / ".cache" / "trace-esp32"
RUNS_ENVIRONMENT = "TRACE_ESP32_RUNS"
# The container engine's own words for a bind source it cannot see (its error text, kept in a launch's stderr).
ENGINE_CANNOT_SEE = "bind source path does not exist"


def root() -> Path:
    path = Path(os.environ[RUNS_ENVIRONMENT]) if os.environ.get(RUNS_ENVIRONMENT) else RUNS_ROOT
    path.mkdir(parents=True, exist_ok=True)
    return path


def make_directory(prefix: str) -> Path:
    """A new private directory under the root, with its real path; the caller removes it."""
    return Path(tempfile.mkdtemp(prefix=prefix, dir=root())).resolve()


@contextmanager
def run_directory(prefix: str) -> Iterator[Path]:
    path = make_directory(prefix)
    try:
        yield path
    finally:
        shutil.rmtree(path)


def engine_cannot_see_message(path: Path) -> str:
    return (f"the container engine cannot see the run directory {path}: it shares only some directories with its "
            f"virtual machine (on Colima, the home directory). Set {RUNS_ENVIRONMENT} to a directory under one it "
            "shares, and run the command again")
