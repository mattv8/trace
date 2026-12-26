"""Which projects share one owner's firmware storage, written by the web server for the worker.

The worker has no access to the account database. A list lies outside every project, so no answer and no export has it.
"""

import json
import os
import tempfile
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path

FIRMWARE_BUDGET_BYTES = 512 * 1024 * 1024
_READY = "ready"


def _folder(root: Path) -> Path:
    return Path(root) / "firmware-workers" / "owners"


def _publish(root: Path, file_name: str, text: str) -> None:
    folder = _folder(root)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=folder, prefix=".")
    try:
        with os.fdopen(descriptor, "w") as output:
            output.write(text)
        os.replace(temporary, folder / file_name)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write(root: Path, owner_id: str, projects: Iterable[str]) -> None:
    """Replace the list of one owner. The caller holds the lock on the owner, or an older list could win."""
    _publish(root, f"{owner_id}.json", json.dumps(sorted(projects)))


def listed(root: Path) -> set[str]:
    """The owners that have a list."""
    return {path.stem for path in _folder(root).glob("*.json")}


def expect_lists(root: Path) -> None:
    """At the start of a server: what the last one wrote may be out of date, so no run begins by it until `write_ready`."""
    (_folder(root) / _READY).unlink(missing_ok=True)
    with suppress(OSError):  # A full disk must not keep the server from starting.
        _folder(root).mkdir(mode=0o700, parents=True, exist_ok=True)


def has_server(root: Path) -> bool:
    """Whether a web server with accounts or a token uses this store. Its worker takes hosted runs."""
    return _folder(root).is_dir()


def write_ready(root: Path) -> None:
    """Say that every owner has a list. From now on a project without one has no owner."""
    _publish(root, _READY, "")


def write_no_accounts(root: Path) -> None:
    """Say that no project here has an owner, and forget the lists of accounts that this store had before."""
    for path in _folder(root).glob("*.json"):
        path.unlink(missing_ok=True)
    write_ready(root)


def is_ready(root: Path) -> bool:
    """Whether the web server has said who owns what, or that nobody does."""
    return (_folder(root) / _READY).exists()


def projects_with(root: Path, name: str) -> tuple[str, ...] | None:
    """All projects of the owner of this one, by the newest list that names it. None if no list does."""
    newest, projects = -1, None
    for path in _folder(root).glob("*.json"):
        try:
            with path.open() as source:  # The file may be replaced meanwhile. Time and names are of the same one.
                written, names = os.fstat(source.fileno()).st_mtime_ns, json.load(source)
        except (OSError, ValueError):
            continue
        if name in names and written > newest:
            newest, projects = written, tuple(names)
    return projects
