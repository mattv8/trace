"""Exercise the glibc-only preload shim locally or in the release container."""

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SHIM = Path(__file__).with_name("noexec_shim.cpp")
NAME = "0-Antmicro.Renode.translate-arm-m-le.so"
IMAGE = os.environ.get("TRACE_RENODE_IMAGE") or os.environ.get("TRACE_EMULATOR_IMAGE") or "trace:local"


def probe(shim: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="trace-noexec-") as folder:
        root = Path(folder)
        source = root / "library.cpp"
        source.write_text('extern "C" int sample() { return 42; }\n')
        library = root / "canonical.so"
        subprocess.run(["g++", "-shared", "-fPIC", str(source), "-o", str(library)], check=True)
        compiled = root / "shim.so"
        subprocess.run(
            ["g++", "-shared", "-fPIC", "-O2", str(shim), "-o", str(compiled),
             f'-DTRACE_RENODE_TLIB_PATH="{library}"', "-ldl"],
            check=True,
        )
        preload = ctypes.CDLL(str(compiled))
        preload.dlsym.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        preload.dlsym.restype = ctypes.c_void_p
        address = preload.dlsym(None, b"dlopen")
        assert address
        libc = ctypes.CDLL(None)
        libc.dlsym.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        libc.dlsym.restype = ctypes.c_void_p
        assert address != libc.dlsym(None, b"dlopen")
        load = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int)(address)
        assert load(None, os.RTLD_NOW)
        exact = root / NAME
        exact.write_bytes(library.read_bytes())
        assert load(os.fsencode(exact), os.RTLD_NOW)
        wrong = root / ("1" + NAME[1:])
        wrong.write_bytes(library.read_bytes())
        assert not load(os.fsencode(wrong), os.RTLD_NOW)
        exact.write_bytes(b"tampered")
        assert not load(os.fsencode(exact), os.RTLD_NOW)
        exact.unlink()
        exact.symlink_to(library)
        assert not load(os.fsencode(exact), os.RTLD_NOW)
        assert not load(os.fsencode(library), os.RTLD_NOW)


def test_noexec_loader_linux() -> None:
    import pytest

    if sys.platform != "linux":
        pytest.skip("the loader requires glibc")
    probe(SHIM)


def test_noexec_loader_in_container() -> None:
    import pytest

    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker is unavailable")
    try:
        image = subprocess.run([docker, "image", "inspect", IMAGE], capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("Docker is unavailable")
    if image.returncode:
        pytest.skip(f"{IMAGE} image is unavailable")
    subprocess.run(
        [docker, "run", "--rm", "--network", "none", "--entrypoint", "python",
         "-v", f"{SHIM}:/tmp/noexec_shim.cpp:ro",
         "-v", f"{Path(__file__).resolve()}:/tmp/test_noexec_shim.py:ro",
         IMAGE, "/tmp/test_noexec_shim.py"],
        check=True,
        timeout=120,
    )


if __name__ == "__main__":
    probe(Path("/tmp/noexec_shim.cpp"))
