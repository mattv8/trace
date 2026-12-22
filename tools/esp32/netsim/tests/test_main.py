import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

PROGRAM = """
import runpy
import signal
import sys
import types

def wait(*args, **kwargs):
    print("ready", flush=True)
    signal.pause()

for name in ("ntp", "pki", "run"):
    module = types.ModuleType("netsim." + name)
    module.run = wait
    module.serve = wait
    sys.modules[module.__name__] = module
suite = types.ModuleType("netsim.suite")
suite.SUITE = "/nonexistent"
suite.load_driver = lambda root, name: types.SimpleNamespace(serve=wait, run=wait)
sys.modules[suite.__name__] = suite
sys.argv = ["netsim", sys.argv[1]]
runpy.run_module("netsim", run_name="__main__")
"""


@pytest.mark.parametrize(("command", "exit_code"), [("ntp", 0), ("network", 143), ("standin", 0), ("selftest", 143)])
def test_sigterm_exit_status(command, exit_code):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    process = subprocess.Popen(
        [sys.executable, "-c", PROGRAM, command],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert process.stdout.readline().strip() == "ready"
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=5)
        assert process.returncode == exit_code
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
