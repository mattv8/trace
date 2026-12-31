import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ADAPTER = Path(__file__).with_name("adapter.py")


def test_extracts_gpio_transitions_and_ignores_renode_logs():
    sys.path.insert(0, str(ADAPTER.parent))
    from adapter import parse_events

    result = parse_events('noise\nTRACE_GPIO 0.125 5 1\nTRACE_GPIO 1.25 5 0\n')
    assert result == [
        {"time_ms": 0.125, "pin": "PA5", "level": 1},
        {"time_ms": 1.25, "pin": "PA5", "level": 0},
    ]


def test_rejects_unbounded_duration(tmp_path):
    sys.path.insert(0, str(ADAPTER.parent))
    import adapter

    firmware = tmp_path / "firmware.elf"
    firmware.write_bytes(b"elf")
    with pytest.raises(ValueError, match="duration"):
        adapter.run(firmware, 0)
    result = subprocess.run(
        [sys.executable, str(ADAPTER), str(firmware), "--duration-ms", "0"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert not result.stdout.strip()


def test_native_executable_captures_events_from_local_scratch(tmp_path):
    firmware = tmp_path / "firmware.elf"
    firmware.write_bytes(b"firmware")
    renode = tmp_path / "renode"
    renode.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        "import sys\n"
        "script = Path(sys.argv[-1]).read_text()\n"
        "assert Path('firmware.elf').read_bytes() == b'firmware'\n"
        "assert Path('stm32f4.repl').is_file()\n"
        "assert Path('capture.py').is_file()\n"
        "assert '@/work/' not in script\n"
        "print('TRACE_READY\\nTRACE_GPIO 1.0 5 1\\nTRACE_DONE')\n"
    )
    renode.chmod(0o755)
    result = subprocess.run(
        [sys.executable, str(ADAPTER), str(firmware), "--renode-native", str(renode)],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(result.stdout)["events"] == [{"time_ms": 1.0, "pin": "PA5", "level": 1}]


def test_native_executable_times_out(tmp_path, monkeypatch):
    sys.path.insert(0, str(ADAPTER.parent))
    import adapter

    firmware = tmp_path / "firmware.elf"
    firmware.write_bytes(b"firmware")
    renode = tmp_path / "renode"
    renode.write_text("#!/bin/sh\nexec sleep 10\n")
    renode.chmod(0o755)
    monkeypatch.setattr(adapter, "TIMEOUT_SECONDS", 0.1)
    killpg = os.killpg
    signals = []

    def record_kill(pid, sig):
        signals.append(sig)
        killpg(pid, sig)

    monkeypatch.setattr(adapter.os, "killpg", record_kill)
    with pytest.raises(subprocess.TimeoutExpired):
        adapter.run(firmware, 10, renode)
    assert signals == [signal.SIGKILL]


@pytest.mark.parametrize("backend", ["native", "docker"])
def test_firmware_scratch_is_private(tmp_path, backend):
    firmware = tmp_path / "firmware.elf"
    firmware.write_bytes(b"firmware")
    executable = tmp_path / ("renode" if backend == "native" else "docker")
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import os, pathlib, stat, sys\n"
        "args = sys.argv[1:]\n"
        "if 'run' in args:\n"
        "    mount = args[args.index('--mount') + 1]\n"
        "    assert mount.endswith(',dst=/work,readonly')\n"
        "    for option, value in [('--network', 'none'), ('--pull', 'never'), "
        "('--memory', '512m'), ('--cpus', '1'), ('--pids-limit', '256'), "
        "('--platform', 'linux/amd64')]:\n"
        "        assert args[args.index(option) + 1] == value\n"
        "    assert '--rm' in args\n"
        "    assert {args[i + 1] for i, arg in enumerate(args) if arg == '--env'} == "
        "{'HOME=/tmp', 'DOTNET_EnableHWIntrinsic=0', 'DOTNET_EnableAVX=0'}\n"
        "    scratch = pathlib.Path(mount.split('src=', 1)[1].split(',dst=', 1)[0])\n"
        "    assert args[args.index('--user') + 1] == f'{os.getuid()}:{os.getgid()}'\n"
        "else:\n"
        "    scratch = pathlib.Path.cwd()\n"
        "assert stat.S_IMODE(scratch.stat().st_mode) == 0o700\n"
        "assert stat.S_IMODE((scratch / 'firmware.elf').stat().st_mode) == 0o600\n"
        "assert (scratch / 'firmware.elf').read_bytes() == b'firmware'\n"
        "print('TRACE_READY\\nTRACE_DONE')\n"
    )
    executable.chmod(0o755)
    command = [sys.executable, str(ADAPTER), str(firmware)]
    if backend == "native":
        command.extend(["--renode-native", str(executable)])
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    result = subprocess.run(
        command, capture_output=True, text=True, env=env, preexec_fn=lambda: os.umask(0), check=False
    )
    assert result.returncode == 0, result.stderr


def build_fixture(tmp_path):
    fixture = ADAPTER.parent / "fixture"
    elf = tmp_path / "blink.elf"
    subprocess.run(
        [
            "clang", "--target=arm-none-eabi", "-mcpu=cortex-m4", "-mthumb",
            "-nostdlib", "-fuse-ld=lld", f"-Wl,-T,{fixture / 'link.ld'}",
            str(fixture / "blink.c"), "-o", str(elf),
        ],
        check=True,
    )
    return elf


@pytest.mark.parametrize("backend", [
    pytest.param("docker", marks=pytest.mark.skipif(
        os.environ.get("TRACE_RENODE_TEST") != "1", reason="requires Renode Docker image")),
    pytest.param("native", marks=pytest.mark.skipif(
        not os.environ.get("TRACE_RENODE_NATIVE"), reason="native Renode is a local-only opt-in")),
])
def test_fixture_runs_in_renode(tmp_path, backend):
    elf = build_fixture(tmp_path)
    command = [sys.executable, str(ADAPTER), str(elf), "--duration-ms", "10"]
    if backend == "native":
        command += ["--renode-native", os.environ["TRACE_RENODE_NATIVE"]]
    result = subprocess.run(
        command, capture_output=True, text=True, check=True,
    )
    report = json.loads(result.stdout)
    assert report["target"] == "STM32F4 GPIO PA5"
    assert [event["level"] for event in report["events"][:2]] == [1, 0]
    assert all(0 <= event["time_ms"] <= 10 for event in report["events"])
