#!/bin/sh
set -eu

# Run inside the release image without network access.
test "$(id -u)" != 0
test -w "${TRACE_HOME:-/data}"
kicad-cli version
ngspice --version
node --version
renode --version
qemu-system-xtensa --version
test -z "$(ldd /opt/qemu/bin/qemu-system-xtensa | grep 'not found' || true)"
# A blank flash image: the ROM prints its banner, then stops at the invalid header, until the bound ends the run.
flash="$(mktemp)"
output="$(mktemp)"
head -c 4194304 /dev/zero | tr '\000' '\377' > "$flash"
status=0
(sleep 8) | timeout -s TERM 6 qemu-system-xtensa -machine esp32 -drive "file=$flash,if=mtd,format=raw" \
  -display none -monitor none -serial stdio -nic none > "$output" 2>&1 || status=$?
test "$status" = 124
grep -q '^ets Jul 29 2019' "$output"
grep -q '^invalid header: 0xffffffff' "$output"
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
