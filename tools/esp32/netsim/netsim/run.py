"""`python -m netsim network`: run the scenario in /work with the UART and MQTT peers and the suite's driver.

Exit codes: 0 the script returned and the observation file ends with its end record; 1 the run failed (a step timed
out, or an exception ended it), in which case the file holds the rows written before the failure and no end record,
and standard error has one line; 2 the scenario or the suite was refused before anything started.
"""

import os
import sys
import threading
import time
from contextlib import ExitStack, closing
from pathlib import Path

from netsim import secrets, timing
from netsim.context import Context, StepTimeout
from netsim.control import ControlChannel
from netsim.observations import Observer
from netsim.peer import BrokerPeer
from netsim.scenario import ScenarioError, load
from netsim.suite import (
    SUITE,
    SuiteError,
    driver_digest,
    load_driver,
    read_tree,
    tree_digest,
)
from netsim.uart import UartLink

WORK = Path("/work")
BROKER_HOST = "broker.netsim.test"
BROKER_PORT = 8883
REFUSED = 2


def forbidden_values(creds: secrets.Secrets) -> list[str]:
    wifi = creds.provision["wifi"]
    return [
        wifi["password"],
        creds.board.password,
        creds.ha.password,
        creds.ota_token,
    ]


def run(work: Path = WORK, root: Path = secrets.ROOT, suite: Path = SUITE) -> int:
    try:
        scenario = load(work / "scenario.json")
        files = read_tree(suite)
        if tree_digest(files) != scenario.suite_sha256:
            raise SuiteError("suite digest differs from the one the scenario records")
        driver = load_driver(suite, "script")
        if scenario.id not in driver.SCENARIOS:
            raise ScenarioError("scenario id has no script in the suite")
    except (ScenarioError, SuiteError, ImportError) as error:
        print(f"network: refused: {error}", file=sys.stderr)
        return REFUSED
    # The driver digest covers the driver/ files only: the suite as a whole is already checked above, and the
    # simulator's own code is identified by the image that runs it.
    try:
        return _run_scenario(work, root, scenario, driver, driver_digest(files))
    except StepTimeout as error:
        print(f"network: step timed out: {error}", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - failures are reported by class name only
        print(f"network: run stopped: {type(error).__name__}", file=sys.stderr)
        return 1


def _run_scenario(work: Path, root: Path, scenario, driver, driver_sha256: str) -> int:
    observer = None
    try:
        creds = secrets.load(root)
        observer = Observer(work / "observations.jsonl", forbidden=forbidden_values(creds),
                            view_message=driver.view_message)
        observer.start(scenario.id, scenario.suite_sha256, driver_sha256)
        with ExitStack() as stack:
            arrival_lock = threading.RLock()
            link = UartLink.connect(work / "uart.sock", driver.classify_uart,
                                    timeout_s=timing.value("uart_connect_timeout"), arrival_lock=arrival_lock)
            uart = stack.enter_context(closing(link))
            peer = stack.enter_context(BrokerPeer(BROKER_HOST, BROKER_PORT, creds.ca, creds.ha,
                                                  topics=driver.SUBSCRIPTIONS, arrival_lock=arrival_lock))
            ctx = Context(
                observer=observer,
                uart=uart,
                peer=peer,
                control=ControlChannel(work / "control", observer),
                clock=time.monotonic,
                sleep=time.sleep,
                deadline=time.monotonic() + timing.wall_seconds(scenario.end_ns / 1e9) + timing.value("run_margin"),
                scenario=scenario,
                secrets=creds,
                device_host=os.environ["NETSIM_DEVICE_HOST"],
                arrival_lock=arrival_lock,
            )
            driver.SCENARIOS[scenario.id](ctx)
            cutoff = ctx.pump()
        observer.end_complete(at=cutoff)
        return 0
    finally:
        if observer is not None:
            observer.close()
