"""PlatformIO step: put the pinned, unmodified controller sources into the build directory.

They belong to the garage-door-opener firmware (MIT, copyright 2026-present mattv8) and are not kept here.
Set TRACE_CONTROLLER_SOURCE to a checkout of that repository to build without a network.
"""

import hashlib
import os
import urllib.request
from pathlib import Path

Import("env")  # noqa: F821 - provided by PlatformIO

COMMIT = "25a914677e80ea7dbf87eb57dd820128aa368d0e"
SOURCE = f"https://raw.githubusercontent.com/mattv8/garage-door-opener/{COMMIT}"
SHA256 = {
    "src/boot_health.h": "e0e0ae45ae09c1d3cfe768cc66b220561774c2d8e0ce7692d2e8d558dbbb02a8",
    "src/control/pulse_state.h": "32e13046138721f14e308670d4b86a4a13c72f4386ad92012ad62df1ecafb41e",
    "src/control/relay_controller.cpp": "df996545b56a33148debe591a787e6ca800d50cefb373c2d66852dd2d6651b01",
    "src/control/relay_controller.h": "32f7c44491eea5a05d7db13a399d8a941081b4dd0c03a868b4299af3ae1ee136",
}


def read(name: str) -> bytes:
    checkout = os.environ.get("TRACE_CONTROLLER_SOURCE")
    if checkout:
        return (Path(checkout) / name).read_bytes()
    with urllib.request.urlopen(f"{SOURCE}/{name}", timeout=30) as response:
        return response.read()


target = Path(env.subst("$BUILD_DIR")) / "controller"  # noqa: F821
for name, expected in SHA256.items():
    data = read(name)
    if hashlib.sha256(data).hexdigest() != expected:
        raise SystemExit(f"{name} is not the pinned file of commit {COMMIT}")
    path = target / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)
env.Append(CPPPATH=[str(target / "src"), str(target / "src" / "control")])  # noqa: F821
env.BuildSources(os.path.join("$BUILD_DIR", "controller_objects"), str(target / "src"))  # noqa: F821
