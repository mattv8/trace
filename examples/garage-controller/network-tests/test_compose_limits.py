"""The Compose file bounds every service's logs, and the emulator's and the driver's file sizes.

The rendered configuration comes from `docker compose config`, which reads the file and starts nothing."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

COMPOSE = Path(__file__).resolve().parents[3] / "tools" / "esp32" / "netsim" / "compose.yml"
MEBIBYTE = 1024 * 1024
FILE_LIMITS = {"emulator": 64 * MEBIBYTE, "driver": 16 * MEBIBYTE}


@pytest.fixture(scope="module")
def services():
    if not shutil.which("docker"):
        pytest.skip("docker compose is unavailable")
    probe = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True, check=False, timeout=30)
    if probe.returncode:
        pytest.skip("docker compose is unavailable")
    # The emulator's image name is required by `config`; a placeholder is enough, since `config` pulls nothing.
    env = {**os.environ, "TRACE_ESP32_IMAGE": "trace-esp32-config-check:none"}
    result = subprocess.run(["docker", "compose", "-f", str(COMPOSE), "--profile", "firmware", "--profile", "selftest",
                             "config", "--format", "json"],
                            capture_output=True, text=True, check=True, timeout=120, env=env)
    return json.loads(result.stdout)["services"]


def test_every_service_bounds_its_logs(services):
    for name, service in services.items():
        logging = service.get("logging", {})
        assert logging.get("driver") == "json-file", name
        options = logging.get("options", {})
        size = re.fullmatch(r"([1-9]\d*)([kKmMgG])", str(options.get("max-size", "")))
        assert size, name
        size_bytes = int(size[1]) * {"k": 1024, "m": MEBIBYTE, "g": 1024 * MEBIBYTE}[size[2].lower()]
        assert size_bytes <= MEBIBYTE, name
        assert 0 < int(options["max-file"]) <= 1, name


@pytest.mark.parametrize("name", sorted(FILE_LIMITS))
def test_the_file_size_limit_is_set_for_the_emulator_and_the_driver(services, name):
    limit = FILE_LIMITS[name]
    fsize = services[name]["ulimits"]["fsize"]
    assert 0 < fsize["soft"] <= fsize["hard"] <= limit
