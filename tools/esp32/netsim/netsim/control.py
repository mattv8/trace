"""Control requests: the driver asks the runner to stop or start a simulator service.

The driver writes `<n>.request` and reads `<n>.done`. The runner performs the
action and writes `<n>.done` as `{"exit": <code>}`. The action list is closed.
"""

import json
import os
from collections.abc import Callable
from pathlib import Path

from netsim.observations import CONTROL_ACTIONS, Observer

ACTIONS = CONTROL_ACTIONS


class ControlError(RuntimeError):
    """A control action was refused, failed, or its reply was malformed."""


class ControlChannel:
    def __init__(self, directory: Path, observer: Observer):
        self._directory = directory
        self._observer = observer
        self._count = 0
        directory.mkdir(exist_ok=True)

    def request(self, action: str, *, at: float, check: Callable[[], None]) -> int:
        if action not in ACTIONS:
            raise ControlError("control action is not in the closed list")
        self._count += 1
        n = self._count
        # The request is recorded before it is visible to the runner: a write that then fails leaves a
        # requested row with no request file, which makes the log incomplete rather than hiding the request.
        self._observer.control(action, "requested", n, at=at)
        check()
        path = self._directory / f"{n}.request"
        temporary = path.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps({"action": action}), encoding="utf-8")
            check()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return n

    def reply(self, n: int) -> int | None:
        """The runner's exit code for request n, or None while it has not answered."""
        path = self._directory / f"{n}.done"
        if not path.exists():
            return None
        try:
            exit_code = json.loads(path.read_text(encoding="utf-8"))["exit"]
        except (ValueError, KeyError, TypeError):
            raise ControlError("malformed control reply") from None
        if not isinstance(exit_code, int) or isinstance(exit_code, bool):
            raise ControlError("malformed control reply")
        return exit_code

    def complete(self, n: int, action: str, exit_code: int, *, at: float) -> None:
        self._observer.control(action, "done", n, at=at)
        if exit_code != 0:
            raise ControlError(f"control action {action} failed")
