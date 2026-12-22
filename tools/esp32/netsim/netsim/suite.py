"""The network suite as the simulator sees it: the mounted directory, its digest, and the driver package.

The suite is trusted code of the person who runs the command. The simulator reads it read-only from /suite, checks the
digest the launcher recorded, and imports `driver` from it without writing bytecode.
"""

import hashlib
import importlib
import os
import stat
import sys
from pathlib import Path
from types import ModuleType

SUITE = Path("/suite")
MAX_FILES = 64
MAX_BYTES = 1024 * 1024
DRIVER_DIRECTORY = "driver/"


class SuiteError(ValueError):
    """The suite directory cannot be read as a suite: a link, a special file, or a limit exceeded."""


def read_tree(root: Path) -> dict[str, bytes]:
    """Regular files under root, by sorted relative POSIX path. Links and special files are refused; __pycache__
    directories are ignored."""
    files: dict[str, bytes] = {}
    total = 0

    def visit(directory: Path, prefix: str) -> None:
        nonlocal total
        for entry in sorted(os.scandir(directory), key=lambda item: item.name):
            if entry.name == "__pycache__":
                continue
            relative = f"{prefix}{entry.name}"
            mode = entry.stat(follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                visit(Path(entry.path), f"{relative}/")
                continue
            if not stat.S_ISREG(mode) or len(files) >= MAX_FILES:
                raise SuiteError(f"suite file is not a regular file of the suite: {relative}")
            data = Path(entry.path).read_bytes()
            total += len(data)
            if total > MAX_BYTES:
                raise SuiteError("suite is larger than 1 MiB")
            files[relative] = data

    try:
        visit(root, "")
    except OSError as error:
        raise SuiteError("suite cannot be read") from error
    return files


def tree_digest(files: dict[str, bytes]) -> str:
    """SHA-256 over the sorted relative paths and contents, each part preceded by its length as 8 bytes big-endian."""
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        for part in (name.encode("utf-8"), data):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def driver_digest(files: dict[str, bytes]) -> str:
    return tree_digest({name: data for name, data in files.items() if name.startswith(DRIVER_DIRECTORY)})


def load_driver(root: Path, name: str) -> ModuleType:
    """Import driver.<name> from the suite, without writing bytecode into the mounted directory."""
    sys.dont_write_bytecode = True
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return importlib.import_module(f"driver.{name}")
