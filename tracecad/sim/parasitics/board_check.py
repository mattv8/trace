"""Compare a design's extracted networks with a filled board of it, at no risk for whoever asks.

The comparison runs in a process of its own with a limited time. An error, a crash or a hang in it, also in the geometry
library, therefore ends as a warning for the networks concerned.
"""

import json
import math
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryFile
from threading import Event, Timer
from typing import IO

from pydantic import ValidationError

from tracecad.sim.interconnect_contracts import Interconnect

from .binding import difference, own_stack
from .layout import Layout

BUDGET_S = 30.0  # For all networks of a design together.

_CONFIRMED, _DIFFERS, _UNVERIFIED = "confirmed", "differs", "unverified"
_LONGEST_REASON = 300
_MOST_OUTPUT = 2**18  # Bytes. The longest answers for all networks of a design take a quarter of it.

Answer = tuple[str, str]  # What came out for one network, and why.


def board_findings(design: dict, board: Path) -> list[dict]:
    """A warning for every extracted network that this filled board does not give, or that was not verified. Never raises.

    KiCad writes new identifiers on every save, so this compares the values and not the file.
    """
    try:
        entries = (design.get("simulation_spec") or {}).get("interconnect") or []
        if not entries:
            return []
        answers, missing = _asked(design, board)
        findings = [_finding(entry["net"], *answers.get(index, (_UNVERIFIED, missing))) for index, entry in enumerate(entries)]
        return [finding for finding in findings if finding]
    except Exception as error:  # noqa: BLE001 - an optional check must not disturb its caller
        return [_finding("the design", _UNVERIFIED, _named(error))]


def comparisons(design: dict, board: Path) -> Iterator[tuple[int, str, str]]:
    """Every network's place in the design with the outcome of its comparison, reading the board once for each stack."""
    layouts: dict[str, Layout] = {}
    for index, entry in enumerate(design["simulation_spec"]["interconnect"]):
        yield index, *_compared(design, board, entry, layouts)


def _compared(design: dict, board: Path, entry: dict, layouts: dict[str, Layout]) -> Answer:
    try:
        declared = Interconnect.model_validate(entry)
        stack = own_stack(declared)
        if stack.digest not in layouts:
            layouts[stack.digest] = Layout(design, board, stack)
        path = difference(declared, layouts[stack.digest])
    except ValidationError as invalid:
        return _UNVERIFIED, _brief("; ".join(error["msg"] for error in invalid.errors()))
    except ValueError as refusal:
        return _UNVERIFIED, _brief(refusal)
    except Exception as error:  # noqa: BLE001 - whatever happens to one network, the others still count
        return _UNVERIFIED, _named(error)
    return (_DIFFERS, f"{declared.id} differs in {path}") if path else (_CONFIRMED, "")


def _asked(design: dict, board: Path) -> tuple[dict[int, Answer], str]:
    """The answers that came in time, and why any others are missing. The process gets no environment but its code."""
    source = str(Path(__file__).resolve().parents[3])
    environment = {"PYTHONPATH": os.pathsep.join(filter(None, (source, os.environ.get("PYTHONPATH"))))}
    try:
        # From a file, so that nobody waits for the process to read before listening to it.
        with TemporaryFile() as question:
            question.write(json.dumps(design).encode())
            question.seek(0)
            output, code, was_late = _heard([sys.executable, "-P", "-m", __name__, str(board)], question, environment)
    except OSError as error:
        return {}, _brief(f"the comparison could not run: {error}")
    answers, last_words = _answers(output)
    if was_late:
        return answers, f"the comparison took longer than {BUDGET_S:g} s"
    if len(output) == _MOST_OUTPUT:
        return answers, f"the comparison wrote more than {_MOST_OUTPUT} bytes"
    return answers, _brief(": ".join(filter(None, (f"the comparison stopped with code {code}", last_words))))


def _heard(command: list[str], question: IO[bytes], environment: dict[str, str]) -> tuple[bytes, int | None, bool]:
    """What a process says until it ends, or up to the largest useful amount, its exit code, and whether its time was over."""
    late = Event()
    with subprocess.Popen(command, env=environment, stdin=question, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        def stop():
            late.set()  # Before the kill, whose effect the reader can see before this thread goes on.
            process.kill()

        clock = Timer(BUDGET_S, stop)
        clock.start()
        try:
            output = process.stdout.read(_MOST_OUTPUT)
            if len(output) < _MOST_OUTPUT:
                process.wait()
        finally:
            clock.cancel()
            process.kill()
    return output, process.returncode, late.is_set()


def _answers(output: bytes) -> tuple[dict[int, Answer], str]:
    """Every valid answer, and the last line that is none."""
    answers, rest = {}, ""
    for line in output.decode(errors="replace").splitlines():
        try:
            index, outcome, reason = json.loads(line)
            valid = type(index) is int and outcome in (_CONFIRMED, _DIFFERS, _UNVERIFIED) and type(reason) is str
        except Exception:  # noqa: BLE001 - a line that cannot be read is none, whatever the decoder raises
            valid = False
        if valid:
            answers[index] = outcome, _brief(reason)
        else:
            rest = line
    return answers, rest


def _finding(net: str, outcome: str, reason: str) -> dict | None:
    if outcome == _CONFIRMED:
        return None
    if outcome == _DIFFERS:
        message = f"Simulations use a network of {net} whose values this board does not give: {reason}. Extract it again."
        return {"severity": "warning", "code": "interconnect_differs", "message": message}
    return {"severity": "warning", "code": "interconnect_unverified",
            "message": f"The network of {net} was not verified on this board: {reason}."}


def _named(error: Exception) -> str:
    return _brief(f"{type(error).__name__}: {error}")


def _brief(reason: object) -> str:
    return " ".join(str(reason).split())[:_LONGEST_REASON]


def _main() -> None:
    # Whoever asked may be gone when the time is over.
    signal.alarm(math.ceil(BUDGET_S) + 1)
    design = json.load(sys.stdin)
    for answer in comparisons(design, Path(sys.argv[1])):
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    _main()
