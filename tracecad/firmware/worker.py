"""Polling worker for existing project firmware queues."""

import argparse
import os
import time
from pathlib import Path

from tracecad.firmware.runner import run_one
from tracecad.store import Store


def poll(store: Store, origin: str, image: str) -> bool:
    worked = False
    for project in store.list():
        name = project["name"]
        if (store.evidence_dir(name).parent / "firmware-lab" / "ledger.sqlite3").is_file():
            worked = run_one(store, name, origin, image) or worked
    return worked


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", required=True, choices=("local", "hosted"))
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    store = Store(Path(os.environ.get("TRACE_HOME", ".trace")).resolve())
    while True:
        if not poll(store, args.origin, args.image):
            time.sleep(1)


if __name__ == "__main__":
    main()
