#!/bin/sh
set -eu

# Run inside the release image without network access.
test "$(id -u)" != 0
test -w "${TRACE_HOME:-/data}"
kicad-cli version
test ! -e /usr/bin/ngspice
sh /app/tools/ngspice/check.sh /opt/ngspice-licenses/digests.lock
test -s /opt/ngspice-licenses/COPYING
test -s /opt/ngspice-licenses/source.lock
test -s /opt/ngspice-licenses/digests.lock
test -s /opt/ngspice-licenses/packages.txt
spice_dir="$(mktemp -d)"
cat > "$spice_dir/smoke.cir" <<'EOF'
Trace smoke test circuit
.option noacct filetype=ascii
V1 in 0 12
R1 in mid 1000
R2 mid 0 2000
A1 %v(mid) %v(out) amp1
.model amp1 gain(in_offset=0 gain=0.5 out_offset=0)
.save v(mid) v(out)
.op
.end
EOF
ngspice -b -r "$spice_dir/smoke.raw" "$spice_dir/smoke.cir" > "$spice_dir/smoke.log" 2>&1
python - "$spice_dir/smoke.raw" "$spice_dir/smoke.log" <<'PY'
import math
import pathlib
import sys
from tracecad.sim.backends import ngspice

raw = pathlib.Path(sys.argv[1]).read_bytes()
log = pathlib.Path(sys.argv[2]).read_bytes()
assert not ngspice.FAILURE_DIAGNOSTIC.search(log), log
parsed = ngspice._parse_raw(raw, 2)
names = parsed["variables"]
row = parsed["values"][-1]
assert math.isclose(row[names.index("v(mid)")], 8.0, rel_tol=1e-9, abs_tol=1e-12), row
assert math.isclose(row[names.index("v(out)")], 4.0, rel_tol=1e-9, abs_tol=1e-12), row

wave = ngspice.run(
    {
        "deck": "Trace electrical analysis\nV1 in 0 PULSE(0 3 0 1e-9 1e-9 1 2)\nR1 in out 1000\nR2 out 0 2000\nC1 out 0 1e-9\n.tran 1e-6 2e-5 0 1e-6",
        "vectors": ["v(out)"],
        "models": {},
    },
    {"analysis": "tran", "duration_s": 2e-5, "step_s": 1e-6, "probes": [{"id": "out", "kind": "voltage"}]},
)
assert wave["version"] == "45.2", wave["version"]
assert math.isclose(wave["traces"][0]["values"][-1], 2.0, rel_tol=1e-5, abs_tol=1e-9), wave["traces"][0]["values"][-1]
PY
rm -rf "$spice_dir"
node --version
renode --version
python - <<'PY'
import hashlib
import json
import os
import pathlib
import resource
import subprocess
import tempfile
from tracecad.firmware import confine

root = pathlib.Path("/opt/renode")
for path in (root / "librenode_noexec.so", root / "tlib/Antmicro.Renode.translate-arm-m-le.so",
             root / "renode-runtime.json"):
    assert path.is_file() and not os.access(path, os.W_OK), path
manifest = json.loads((root / "renode-runtime.json").read_text())
for name in ("renode", "librenode_noexec.so", "tlib/Antmicro.Renode.translate-arm-m-le.so"):
    assert manifest[name] == hashlib.sha256((root / name).read_bytes()).hexdigest(), name
assert type(manifest["bundle_files"]) is int and manifest["bundle_files"] > 0
files = sorted((p for p in (root / "bundle").rglob("*") if p.is_file()),
               key=lambda p: p.relative_to(root).as_posix())
data = "".join(f"{p.relative_to(root).as_posix()} {hashlib.sha256(p.read_bytes()).hexdigest()}\n" for p in files)
assert len(files) == manifest["bundle_files"]
assert hashlib.sha256(data.encode()).hexdigest() == manifest["bundle_sha256"]
env = dict(os.environ, LD_PRELOAD=str(root / "librenode_noexec.so"),
           DOTNET_BUNDLE_EXTRACT_BASE_DIR=str(root / "bundle"), DOTNET_EnableDiagnostics="0",
           DOTNET_EnableWriteXorExecute="0", DOTNET_GCHeapHardLimit="0x10000000")
def prepare():
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024,) * 2)
    confine.confine()
with tempfile.TemporaryDirectory() as folder:
    platform = pathlib.Path(folder) / "stm32f4.repl"
    source = (root / "platforms/cpus/stm32f4.repl").read_text()
    # SVD register names are optional and the upstream URL is unavailable offline.
    platform.write_text("\n".join(line for line in source.splitlines() if "ApplySVD @https:" not in line))
    command = f'mach create "w"; machine LoadPlatformDescription @{platform}; python "import System; System.Environment.Exit(0)"'
    p = subprocess.Popen([str(root / "renode"), "--disable-xwt", "--console", "-e", command],
                         env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         preexec_fn=prepare)
    try:
        p.wait(timeout=120)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        raise
    output = p.stdout.read()
    assert p.returncode == 0, output
PY
qemu-system-xtensa --version
test -z "$(ldd /opt/qemu/bin/qemu-system-xtensa | grep 'not found' || true)"
c6_qemu=/opt/qemu/bin/qemu-system-riscv32
c6_rom=/opt/qemu/share/qemu/esp32c6_rev0_rom.elf
"$c6_qemu" --version
test -z "$(ldd "$c6_qemu" | grep 'not found' || true)"
test "$(sha256sum "$c6_qemu" | cut -d ' ' -f 1)" = "$(cat "$c6_qemu.sha256")"
test ! -e /opt/qemu/share/qemu/esp32c6-rom.bin
test -s /opt/qemu-licenses/esp-rom-elfs.LICENSE
test -s /opt/qemu-licenses/esp-rom-elfs.NOTICE
test -s /opt/qemu-licenses/esp-rom-elfs.COPYRIGHT.rst
test -s /opt/qemu-licenses/esp-rom-elfs.COPYING.NEWLIB
printf '%s  %s\n' \
  '788e1d38724aeb8fd974fa10c4a7b089c02627d35342ce84b9e0b12b239f3551' "$c6_rom" | sha256sum -c -
# The emulators' health check runs in a Python that its user cannot read, so the kernel lets no other process into it.
test ! -r "$(command -v closed-python)"
closed-python -I -S -c 'import ctypes, json, socket
PR_GET_DUMPABLE = 3
dumpable = ctypes.CDLL(None).prctl(PR_GET_DUMPABLE, 0, 0, 0, 0)
assert dumpable in (0, 2), dumpable'
# A blank flash image: the ROM prints its banner, then finds the invalid header. QEMU says that it is terminated only if it
# still ran at that moment.
flash="$(mktemp)"
output="$(mktemp)"
head -c 4194304 /dev/zero | tr '\000' '\377' > "$flash"
timeout 60 qemu-system-xtensa -machine esp32 -drive "file=$flash,if=mtd,format=raw" \
  -display none -monitor none -chardev "file,id=rom,path=$output,append=on" -serial chardev:rom -nic none >> "$output" 2>&1 &
while [ -e "/proc/$!/exe" ] && ! grep -q '^invalid header: 0xffffffff' "$output"; do sleep 0.1; done
kill "$!" 2>/dev/null || true
wait "$!" || true
if ! sed -n '/^ets Jul 29 2019/,$p' "$output" | sed -n '/^invalid header: 0xffffffff/,$p' | grep -q 'terminating on signal 15'; then
  echo "Blank flash image: expected the ROM's banner, its invalid header and then the end by signal 15, got:" >&2
  cat "$output" >&2
  rm -f "$flash" "$output"
  exit 1
fi
# The C6 ROM's default console is the modeled USB-JTAG serial channel.
timeout -k 5 30 "$c6_qemu" -machine esp32c6,trace-end-ns=1000000000 -bios "$c6_rom" \
  -drive "file=$flash,if=mtd,format=raw,snapshot=on" -icount shift=3,align=off,sleep=off \
  -display none -monitor none -serial null -serial null -serial "file:$output" -nic none
if ! sed -n '/^ESP-ROM:esp32c6-/,$p' "$output" | grep -q '^invalid header: 0xffffffff'; then
  echo "Blank C6 flash image: expected the licensed ROM banner and invalid header, got:" >&2
  cat "$output" >&2
  rm -f "$flash" "$output"
  exit 1
fi
rm -f "$flash" "$output"
test -d "$KICAD10_FOOTPRINT_DIR"
test -d "$KICAD10_3DMODEL_DIR"
test -d "$KICAD10_SYMBOL_DIR"
test -f "$KICAD10_SYMBOL_DIR/trace-library.json"
# Offline lookup: supplier keys are unset, so only KiCad's libraries answer.
env -u TRACE_DIGIKEY_CLIENT_ID -u TRACE_DIGIKEY_CLIENT_SECRET -u TRACE_DIGIKEY_ACCOUNT_ID -u TRACE_MOUSER_API_KEY \
  python -c 'from tracecad.parts import create_lookup
result = create_lookup().find("STM32F103C8T6")
assert result["status"] == "found", result["status"]
assert result["matches"][0]["version"] is not None'
python -c 'from tracecad.parts.fixed_function import fixed_function
from tracecad.parts.kicad import KICAD
library = KICAD.library()
for part in ("AP2112K-3.3TRG1", "LM358DR", "74HC595D"):
    assert fixed_function(library, part), part
for part in ("STM32F103C8T6", "CP2102N-A02-GQFN24", "TPS2116DRLR",
             "NBM7100ABQX", "LTC3886EUKG", "MCP16502-EMC"):
    assert not fixed_function(library, part), part'
test -s /opt/kisi/LICENSE
test -s /opt/kisi/SOURCE
env -u TRACE_EMULATOR_DIR python -c 'import json, pathlib
from tracecad import impedance
example = pathlib.Path("/app/examples/interconnect/plane-feed")
stack = json.loads((example / "stack.json").read_text())
answer = impedance.calculate(example / "board.kicad_pcb", stack, ["V5"])["nets"]["V5"]
assert {round(row["ohm"]) for row in answer["segments"]} == {55, 117}, answer'
test -f /app/tools/mcu/cli.js
test -d /app/tools/mcu/node_modules/avr8js
test -d /app/tools/mcu/node_modules/rp2040js
test -f /app/tools/renode/adapter.py
test -f /app/firmware/rmt_host/capture.cpp
command -v c++
