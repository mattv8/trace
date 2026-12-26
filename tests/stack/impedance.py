"""Ask for one impedance inside the worker's container and say on stdout, as JSON lines, when kisi had its turn."""

import json
import os
import threading
import time
from pathlib import Path

from tracecad import impedance
from tracecad.firmware.execution import IMPEDANCE, Interlock
from tracecad.firmware.kisi import Unavailable

EXAMPLE = Path("/app/examples/interconnect/plane-feed")
NET = "V5"
LOOK_SECONDS = 0.02


def say(event: str, **more) -> None:
    print(json.dumps({"event": event, "at": time.time(), **more}), flush=True)


def watch(turn: Interlock, answered: threading.Event) -> None:
    """Say when kisi's turn was first and last seen."""
    while not turn.works(IMPEDANCE):
        if answered.wait(LOOK_SECONDS):
            return
    say("works")
    last = time.time()
    while turn.works(IMPEDANCE):
        last = time.time()
        time.sleep(LOOK_SECONDS)
    say("worked", until=last)


answered = threading.Event()
turn = Interlock(Path(os.environ.get("TRACE_HOME", ".trace")).resolve(), exclusive=True)
watcher = threading.Thread(target=watch, args=(turn, answered))
watcher.start()
say("asked")
try:
    answer = impedance.calculate(EXAMPLE / "board.kicad_pcb", json.loads((EXAMPLE / "stack.json").read_text()), [NET],
                                 precise=True)["nets"][NET]
except Unavailable as error:
    answer = {"state": "unavailable", "reason": str(error), "segments": []}
finally:
    answered.set()
    watcher.join()
say("answer", state=answer["state"], reason=answer["reason"], ohm=[segment["ohm"] for segment in answer["segments"]])
