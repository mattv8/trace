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
test -f /app/tools/mcu/cli.js
test -d /app/tools/mcu/node_modules/avr8js
test -d /app/tools/mcu/node_modules/rp2040js
test -f /app/tools/renode/adapter.py
test -f /app/firmware/rmt_host/capture.cpp
command -v c++
