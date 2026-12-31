"""One rule for every run: with NETSIM_REQUIRE_ALL_TESTS=1 a skipped test is a failed test.

CI runs the tests on a checkout with the variable set, where nothing should be skipped, so a skip cannot hide there. Without
the variable, a skip is reported with its reason, as usual.
"""

import os
import sys
from functools import partial
from pathlib import Path

import pytest
from netsim import pki

FIXTURE_SUITE = Path(__file__).resolve().parent / "suite"
FIXTURE_DEVICE_HOST = "widget.netsim.test"


@pytest.fixture(autouse=True)
def fixture_pki(monkeypatch):
    monkeypatch.setattr(pki, "generate", partial(pki.generate, acl_path=FIXTURE_SUITE / "acl.conf",
                                                device_host=FIXTURE_DEVICE_HOST))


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
