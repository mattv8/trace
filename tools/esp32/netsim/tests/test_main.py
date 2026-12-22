import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(("command", "exit_code"), [("selftest", 143), ("ntp", 0), ("standin", 0)])
def test_sigterm_exit_status(command, exit_code):
    program = """
import runpy
import signal
import sys
import types

def wait(*args, **kwargs):
    print("ready", flush=True)
    signal.pause()

for name in ("ntp", "pki", "selftest", "standin"):
    module = types.ModuleType("netsim." + name)
    module.run = wait
    module.serve = wait
    sys.modules[module.__name__] = module
sys.argv = ["netsim", sys.argv[1]]
runpy.run_module("netsim", run_name="__main__")
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    process = subprocess.Popen(
        [sys.executable, "-c", program, command],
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
