"""Answers the checks of a long record in a process of its own, with memory of its own.

The rules are those of models.evaluate, which evidence uses too. It gets only the events that can change an answer.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from tracecad.firmware.ledger import Reader
from tracecad.firmware.models import Check, Scenario, SerialMatches, evaluate
from tracecad.own_code import module_command
from tracecad.sim.allowance import TICK_S

if TYPE_CHECKING:  # It loads numpy, which this process does without.
    from tracecad.firmware.recorder import Recorder

MEMORY_BYTES = 320 * 1024 * 1024  # For the events and the checks, beside what the process has once it has started.
TOO_MANY = "This run has more pin events than there is memory to check. Its record is complete."
_NO_MEMORY = 3  # The exit code of the process that ran out of it.
_one_at_a_time = threading.Lock()


def check(root: Path, run_id: str, scenario: Scenario, recorder: Recorder, tick: Callable[[], object]) -> dict:
    """`{"status", "checks"}` as models.evaluate gives it. `tick` is called while it works and may raise to end it."""
    if not scenario.checks:
        return evaluate(scenario, [])
    request = json.dumps({
        "root": str(Path(root).resolve()), "run_id": run_id, "scenario": scenario.model_dump(mode="json"),
        "serial": recorder.serial_matches.stored(), "restarted": recorder.restarted,
        "c6_evidence": recorder.c6_evidence, "target": getattr(recorder, "target", None),
        "inconclusive_feedback": recorder.inconclusive_feedback, "memory_bytes": MEMORY_BYTES})
    while not _one_at_a_time.acquire(timeout=TICK_S):
        tick()
    try:
        code, answer = _run(request, tick)
    finally:
        _one_at_a_time.release()
    if code in (_NO_MEMORY, -signal.SIGKILL):
        return _unanswered(scenario)
    if code:
        raise ValueError("the checks could not be answered")
    return json.loads(answer)


def _run(request: str | None, tick: Callable[[], object]) -> tuple[int, str]:
    with subprocess.Popen(module_command("tracecad.firmware.checking"), text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            while True:
                tick()
                try:
                    answer, _ = process.communicate(request, timeout=TICK_S)
                    return process.returncode, answer
                except subprocess.TimeoutExpired:
                    request = None  # The process has it, or gets it with the next look.
        except BaseException:
            process.kill()
            raise


def _unanswered(scenario: Scenario) -> dict:
    checks = [{**item, "status": "unknown", "detail": TOO_MANY} for item in (
        {"kind": check.kind, "gpio": check.gpio} if isinstance(check, Check) else check.model_dump()
        for check in scenario.checks)]
    return {"status": "unknown", "checks": checks}


def _events(root: str, run_id: str) -> Iterator[dict]:
    """In pages, so that nobody who writes has to wait for this."""
    reader, after = Reader(Path(root)), 0
    has_more = True
    while has_more:
        page = reader.events(run_id, after)
        yield from page["events"]
        after, has_more = page["next"], page["more"]


def relevant(scenario: Scenario, events: Iterator[dict], *, c6: bool = False) -> list[dict]:
    """The events that models.evaluate needs for its answer. Of feedback it only asks whether each input was known at
    the start of the observation and whether any level was unknown since."""
    pins = {check.gpio for check in scenario.checks if isinstance(check, Check)}
    if c6:
        pins |= scenario.input_pins
    before: dict[int, dict] = {}
    at_start: dict[int, dict] = {}
    unknown: dict | None = None
    kept = []
    for event in events:
        if event["kind"] == "feedback":
            if event["at_ns"] < scenario.observe_from_ns:
                before[event["gpio"]] = event
                continue
            if event["at_ns"] == scenario.observe_from_ns:
                at_start[event["gpio"]] = event
            if unknown is None and event["level"] not in (0, 1):
                unknown = event
        elif event["kind"] in ("reset", "unknown") or event["kind"] == "gpio" and event["gpio"] in pins:
            kept.append(event)
    return kept + [*before.values(), *at_start.values()] + ([unknown] if unknown else [])


def _vm_data_bytes() -> int:
    """What this process already has of the memory that RLIMIT_DATA counts. Linux only."""
    status = Path("/proc/self/status").read_text(encoding="ascii", errors="replace")
    line = next(line for line in status.splitlines() if line.startswith("VmData:"))
    return int(line.split()[1]) * 1024


def main() -> None:
    request = json.loads(sys.stdin.read())
    if sys.platform == "linux":  # Only there an allocation then fails cleanly.
        import resource

        most = _vm_data_bytes() + request["memory_bytes"]
        resource.setrlimit(resource.RLIMIT_DATA, (most, most))
    scenario = Scenario.model_validate(request["scenario"])
    try:
        events = _events(request["root"], request["run_id"])
        answer = evaluate(scenario, relevant(scenario, events, c6=request["c6_evidence"] is not None),
                          serial=SerialMatches.restored(request["serial"]), restarted=request["restarted"],
                          c6_evidence=request["c6_evidence"],
                          inconclusive_feedback=request["inconclusive_feedback"], target=request.get("target"))
    except MemoryError:
        sys.exit(_NO_MEMORY)
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
