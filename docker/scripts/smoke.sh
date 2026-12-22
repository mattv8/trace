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
test -f /app/tools/mcu/cli.js
test -d /app/tools/mcu/node_modules/avr8js
test -d /app/tools/mcu/node_modules/rp2040js
test -f /app/tools/renode/adapter.py
test -f /app/firmware/rmt_host/capture.cpp
command -v c++
