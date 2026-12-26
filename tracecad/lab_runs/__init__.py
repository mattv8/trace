"""Lab runs that wait for their turn, can be stopped and may take as long as the project allows.

Importing this package costs next to nothing: the worker asks it only for the time limit of a project.
"""

import math
import threading
from pathlib import Path

from . import rows

LONG_SECONDS = 60.0  # A run that worked for longer than this is a long one.
DEFAULT_SECONDS = 600.0
LEAST_SECONDS = 10.0
NOBODY = "local"  # Asked to stop without an account.


class InvalidLimit(ValueError):
    """The text names the field and what is wrong with it."""


def checked_limit(value: object, field: str = "max_seconds") -> float:
    """A time limit that somebody asks for, or InvalidLimit."""
    try:
        seconds = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else math.nan
    except OverflowError:
        seconds = math.inf
    if not math.isfinite(seconds) or seconds < LEAST_SECONDS:
        raise InvalidLimit(f"{field}: must be a number of seconds, at least {LEAST_SECONDS:g}")
    return seconds


def limit(store, name: str) -> float:
    """How many seconds one calculation of this project may take. Reads by path: checks no right and creates nothing."""
    return rows.project_limit(store, name) or DEFAULT_SECONDS


def set_limit(store, name: str, max_seconds: object, run: str | None = None, *, raise_only: bool = False) -> float:
    """Change the project's number and return it. Open calculations that follow it get more time at once, never less.

    With `run` this run gets at least so much. With `run` or `raise_only` the project's number is only raised."""
    from ..firmware import runs as firmware_runs

    seconds = checked_limit(max_seconds)
    is_firmware = run is not None and firmware_runs.plain_id(run) is not None
    if is_firmware:
        firmware_runs.found(store, name, run)
    elif run is not None and runs_of(store).find(name, run) is None:
        raise FileNotFoundError(run)
    if run is not None or raise_only:
        project = rows.raise_limit(store, name, run, seconds, DEFAULT_SECONDS)
    else:
        rows.set_project_limit(store, name, seconds)
        project = seconds
    if (here := _runs.get(_root(store))) is not None:
        here.raise_limits(name, project)
        if run is not None:
            here.raise_limits(name, seconds, run)
    firmware_runs.raise_limits(store, name, project)
    if is_firmware:
        firmware_runs.raise_limits(store, name, seconds, run)
    return project


_runs: dict = {}
_runs_lock = threading.Lock()


def _root(store) -> str:
    return str(Path(store.root).resolve())


def runs_of(store):
    """The runs of this process for this store. The page and the agents of one server share them."""
    from .running import Runs

    with _runs_lock:
        if (root := _root(store)) not in _runs:
            _runs[root] = Runs(getattr(store, "_store", store))
        return _runs[root]
