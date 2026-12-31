"""Tests of the garage controller's driver, run against the simulator's code and the suite's own package.

The suite directory (the example) is put on the path, so `driver` is the suite's package; the simulator's package
`netsim` comes from tools/esp32/netsim. With NETSIM_REQUIRE_ALL_TESTS=1 a skipped test is a failed test.
"""

import os
import sys
from functools import partial
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SUITE = HERE.parents[1] / "network"
SIMULATOR = HERE.parents[3] / "tools" / "esp32" / "netsim"
for path in (HERE, SUITE, SIMULATOR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from netsim import pki


@pytest.fixture(autouse=True)
def suite_pki(monkeypatch):
    monkeypatch.setattr(pki, "generate", partial(pki.generate, acl_path=SUITE / "acl.conf",
                                                device_host="garage-controller.local"))


def _driver_modules() -> set[str]:
    return {name for name in sys.modules if name == "driver" or name.startswith("driver.")}


@pytest.fixture(autouse=True)
def own_driver_package():
    """A test that loads a suite's driver package leaves no trace: the package name is the same for every suite, so
    the modules a test added are removed afterwards, and the ones that were loaded before are put back as they were
    (the helpers keep references to their classes)."""
    before = {name: sys.modules[name] for name in _driver_modules()}
    path, bytecode = sys.path[:], sys.dont_write_bytecode
    yield
    for name in _driver_modules() - before.keys():
        del sys.modules[name]
    sys.modules.update(before)
    sys.path[:] = path
    sys.dont_write_bytecode = bytecode


REQUIRE_ALL = os.environ.get("NETSIM_REQUIRE_ALL_TESTS") == "1"


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if REQUIRE_ALL and report.skipped:
        report.outcome = "failed"
        report.longrepr = f"skipped, but NETSIM_REQUIRE_ALL_TESTS=1 requires every test to run: {report.longrepr}"
