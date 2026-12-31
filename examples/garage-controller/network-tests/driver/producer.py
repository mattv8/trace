"""Produces the stored observation files and pin taps of the four scenarios: the real scripts (driver.script) run
against the deterministic fake peers of fakes.py, writing the observation file and the tap. Nothing is written by hand.

    PYTHONPATH=examples/garage-controller/network:tools/esp32/netsim python examples/garage-controller/network-tests/driver/producer.py <empty output directory> [scenario-id]
    -> <scenario-id>-observations.jsonl, <scenario-id>-tap.txt, <scenario-id>-run.json (all four without an id)

Install the pinned netsim test dependencies from tools/esp32/netsim/requirements.txt first. The tests regenerate the
same bytes and compare them with the stored files in network-tests/data.
"""

import contextlib
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

from driver import script
from fakes import FakeUploader, World, build
from tap_fixture import tap_text

# FIXTURE ONLY. The digests a produced file's start record carries: fixed constants, so the stored files do not change
# with every edit of a test or of the suite. A real run carries the real digests of the suite and its driver.
FIXTURE_SUITE_SHA256 = hashlib.sha256(b"trace-netsim-fixture-suite").hexdigest()
FIXTURE_DRIVER_SHA256 = hashlib.sha256(b"trace-netsim-fixture-driver").hexdigest()
# FIXTURE ONLY: the run-private part of the sentinel topic, fixed so the stored broker-restart file does not change.
FIXTURE_SENTINEL_TOKEN = "0123456789abcdef"
RUN_SCHEMA = "trace.network-fixture-run/1"
HANDSHAKE_AFTER_CONFIGURE_S = 3.6  # the real run's handshake came 3.5 to 3.6 s after its configure restart

# The virtual end of each fixture run, in seconds.
END_BY_SCENARIO = {
    "provisioning": 90.0,
    "broker-restart": 240.0,
    "silent-time-server": 600.0,
    "update-refusals": 120.0,
}
# The control actions the runner performs, as it hands them over: number, action and exit code.
ACTIONS = {
    "broker-restart": [{"action": "stop-broker", "exit": 0, "n": 1}, {"action": "start-broker", "exit": 0, "n": 2}],
}


@contextlib.contextmanager
def _fixture_hooks(world: World):
    """Replace the randomness and the uploader of the scripts for the length of one fixture run."""
    saved = script.random_token, script.make_uploader
    script.random_token = lambda: FIXTURE_SENTINEL_TOKEN
    script.make_uploader = lambda ctx: FakeUploader(world)
    try:
        yield
    finally:
        script.random_token, script.make_uploader = saved


def produce(out: Path, scenario_id: str) -> None:
    """One scenario's script against the fake peers, with its observation file, its tap and its facts."""
    end_s = END_BY_SCENARIO[scenario_id]
    world = World(end_at=end_s, silent_time=scenario_id == "silent-time-server")
    world.mute_windows = [(0.0, 3.0)]  # the first readiness stretch: the first probe goes unanswered
    ctx = build(out, world, scenario_id)
    try:
        ctx.observer.start(scenario_id, FIXTURE_SUITE_SHA256, FIXTURE_DRIVER_SHA256)
        with _fixture_hooks(world):
            script.SCENARIOS[scenario_id](ctx)
        ctx.pump()
        ctx.observer.end_complete(at=ctx.pump())
    finally:
        ctx.observer.close()
    start_boot, configure_boot = world.boot_times[0], world.boot_times[1]
    (out / f"{scenario_id}-tap.txt").write_text(
        tap_text(boot_start_ns=int(start_boot * 1e9), boot_configure_ns=int(configure_boot * 1e9),
                 end_ns=int(end_s * 1e9)),
        encoding="utf-8",
    )
    os.replace(out / "observations.jsonl", out / f"{scenario_id}-observations.jsonl")
    facts = {
        "actions": ACTIONS.get(scenario_id, []),
        "ap_handshake_ns": int((configure_boot + HANDSHAKE_AFTER_CONFIGURE_S) * 1e9),
        "driver_sha256": FIXTURE_DRIVER_SHA256,
        "end_ns": int(end_s * 1e9),
        "scenario": scenario_id,
        "schema": RUN_SCHEMA,
    }
    (out / f"{scenario_id}-run.json").write_text(json.dumps(facts, separators=(",", ":"), sort_keys=True) + "\n",
                                                 encoding="utf-8")
    shutil.rmtree(out / "control", ignore_errors=True)


if __name__ == "__main__":
    target = Path(sys.argv[1])
    if target.exists() and any(target.iterdir()):
        raise SystemExit("the output directory must be empty")
    target.mkdir(parents=True, exist_ok=True)
    for name in sys.argv[2:] or END_BY_SCENARIO:
        produce(target, name)
        print("produced", name)
